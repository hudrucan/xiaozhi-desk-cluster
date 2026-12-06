"""Core readiness and online config sync with an admin-only control panel."""
import asyncio,hashlib,json,logging,math,pathlib,time
import probatio
from aiohttp import web
from homeassistant.components import backup,panel_custom,websocket_api,persistent_notification,frontend
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from .reminder import PendingReminder
from homeassistant.components.http import HomeAssistantView,StaticPathConfig

_LOGGER=logging.getLogger(__name__)
DOMAIN='desk_cluster'
SOCKET='/run/desk-cluster/bridge.sock'
AUTO_SYNC_POLL=60
AUTO_SYNC_INTERVAL=20*60
AUTO_SYNC_PENDING=2*60
AUTO_SYNC_BACKOFF=5*60

async def bridge(action,**data):
 async with asyncio.timeout(10):
  reader,writer=await asyncio.open_unix_connection(SOCKET,limit=65536)
  try:
   writer.write(json.dumps(dict(action=action,**data)).encode()+b'\n');await writer.drain()
   raw=await reader.readline()
   if len(raw)>65536:raise ValueError('Cluster response too large')
   result=json.loads(raw)
   if result.get('ok') is not True:raise ValueError('Cluster operation unavailable')
   return result['value']
  finally:writer.close();await writer.wait_closed()

class Readiness(HomeAssistantView):
 url='/api/desk_cluster/ready'
 name='api:desk_cluster:ready'
 requires_auth=False
 def __init__(self,hass):self._desk_hass=hass
 def _read_authorities(self):
  from .recording_remote import guard_status
  authority=guard_status(self._desk_hass)
  observations=dict(version=1,workloads=[],guarded=True,before_native_setup=False,owner_reads=0,failed_reads=0)
  if pathlib.Path(self._desk_hass.config.path('.storage/desk_camera_observation_authority')).is_file():
   from .observation_remote import status as observation_status
   observations=observation_status(self._desk_hass)
  commands=dict(version=1,workloads=[],guarded=True,before_native_setup=False)
  if pathlib.Path(self._desk_hass.config.path('.storage/desk_camera_command_authority')).is_file():
   from .command_remote import status as command_status
   commands=command_status(self._desk_hass)
  return authority,observations,commands
 async def get(self,request):
  # Policy reads must stay off HA's event loop, including optional-file probes.
  authority,observations,commands=await self._desk_hass.async_add_executor_job(self._read_authorities)
  ready=(not commands['workloads'] or commands['guarded'] and commands['before_native_setup']) and (not observations['workloads'] or observations['guarded'] and observations['before_native_setup']) and self._desk_hass.is_running and authority['guarded'] and (not authority['workloads'] or authority['before_native_setup'])
  return web.json_response({'ready':ready,'recording_authority':authority,'observation_authority':observations,'command_authority':commands},status=200 if ready else 503)

async def sync_config(hass,state,ticket):
 created=None;imported=False;terminal=False
 try:
  manager=backup.async_get_manager(hass)
  # Native registry saves are delayed. Do not alter Store internals or fire a
  # shutdown event to flush them. A later disk write remains visibly pending.
  state.update(stage='preparing',error=None)
  await asyncio.sleep(15)
  state['stage']='creating_snapshot'
  created=await manager.async_create_backup(agent_ids=['backup.local'],include_addons=None,
   include_all_addons=False,include_database=True,include_folders=None,
   include_homeassistant=True,name='Desk Cluster sync',password=None,
   extra_metadata={'desk_cluster_sync':ticket})
  local=manager.local_backup_agents['backup.local']
  await local.async_get_backup(created.backup_job_id)
  path=local.get_backup_path(created.backup_job_id)
  state['stage']='replicating'
  await bridge('import',ticket=ticket,filename=path.name,backup_id=created.backup_job_id)
  imported=True
  for _ in range(180):
   status=await bridge('status');operation=status.get('operation',{})
   if operation.get('state') in ('complete','failed'):
    terminal=True
    if operation['state']=='failed':raise ValueError('Replication failed')
    state.update(stage='complete',error=None);return True
   await asyncio.sleep(2)
  raise TimeoutError('Replication still pending')
 except Exception:
  state.update(stage='failed',error='Sync did not complete. Local changes remain; check cluster status before retrying.')
  _LOGGER.warning('Cluster config sync did not complete; private details withheld')
  if not imported:
   try:await bridge('abort',ticket=ticket)
   except Exception:pass
  return False
 finally:
  # Only remove the exact backup this operation created, after the importer is
  # finished. Never delete a user backup or a possibly still-open input archive.
  if created and (terminal or not imported):
   try:await manager.async_delete_backup(created.backup_job_id,agent_ids=['backup.local'])
   except Exception:_LOGGER.warning('Cluster temporary backup cleanup deferred')
  state['task']=None

async def start_sync(hass,state):
 if not hass.is_running or state['task'] is not None:raise ValueError('Core is busy or not ready')
 reservation=await bridge('begin')
 state.update(stage='preparing',error=None)
 task=hass.async_create_background_task(sync_config(hass,state,reservation['ticket']),'desk_cluster_sync')
 state['task']=task
 return task

async def automatic_sync(hass,state):
 last_success=None
 started=time.monotonic()
 retry_at=started
 pending_since=None
 pending_epoch=None
 while True:
  await asyncio.sleep(AUTO_SYNC_POLL)
  if not hass.is_running:
   pending_since=None
   continue
  try:
   status=await bridge('status')
   now=time.monotonic()
   if (not hass.is_running or state['task'] is not None
       or not status.get('node') or status.get('owner')!=status['node']
       or status.get('state')!='active' or status.get('ready') is not True
       or status.get('pending_disk_changes') is not True
       or status.get('operation',{}).get('state') in ('preparing','replicating')):
    pending_since=None
    continue
   epoch=(status['node'],status.get('term'),status.get('checkpoint_revision'))
   if pending_since is None or pending_epoch!=epoch:
    pending_since=now
    pending_epoch=epoch
   if now<retry_at or now-pending_since<AUTO_SYNC_PENDING:
    continue
   checkpoint_at=status.get('checkpoint_at')
   if type(checkpoint_at) in (int,float) and math.isfinite(checkpoint_at) and checkpoint_at>0:
    if time.time()-checkpoint_at<AUTO_SYNC_INTERVAL:
     continue
   elif last_success is None and now-started<AUTO_SYNC_INTERVAL:
    continue
   if last_success is not None and now-last_success<AUTO_SYNC_INTERVAL:
    continue
   task=await start_sync(hass,state)
   # Cancelling the scheduler should not interrupt its shared publication job.
   if await asyncio.shield(task):
    last_success=time.monotonic()
    pending_since=None
   else:
    retry_at=time.monotonic()+AUTO_SYNC_BACKOFF  # sync_config already logged the failure.
  except asyncio.CancelledError:raise
  except Exception:
   pending_since=None
   retry_at=time.monotonic()+AUTO_SYNC_BACKOFF
   _LOGGER.warning('Automatic Cluster config sync deferred; retry in five minutes')

@websocket_api.websocket_command({probatio.Required('type'):'desk_cluster/recording_session',probatio.Required('value'):dict})
@websocket_api.async_response
async def recording_session_command(hass,connection,msg):
 try:
  source=hass.data[DOMAIN]['recording_source']
  value=await source.viewer_manager().action(connection.user.id,msg['value'])
  connection.send_result(msg['id'],value)
 except asyncio.CancelledError:raise
 except Exception:connection.send_error(msg['id'],'recording_unavailable','Recording closed or worker unavailable; close and retry.')

@websocket_api.websocket_command({probatio.Required('type'):'desk_cluster/thumbnail_scope',probatio.Required('value'):dict})
@websocket_api.async_response
async def thumbnail_scope_command(hass,connection,msg):
 try:
  source=hass.data[DOMAIN]['recording_source']
  result=await source.thumbnail_manager().focus(connection.user.id,msg['value'])
  connection.send_result(msg['id'],result)
 except Exception:connection.send_error(msg['id'],'thumbnail_scope_unavailable','Folder preview unavailable; reopen the folder.')

@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required('type'):'desk_cluster/status'})
@websocket_api.async_response
async def status_command(hass,connection,msg):
 try:
  status=await bridge('status');state=hass.data[DOMAIN]
  status['preparation']={k:state[k] for k in ('stage','error')}
  connection.send_result(msg['id'],status)
 except Exception:connection.send_error(msg['id'],'cluster_unavailable','Cluster status unavailable; retry shortly.')

@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required('type'):'desk_cluster/sync'})
@websocket_api.async_response
async def sync_command(hass,connection,msg):
 state=hass.data[DOMAIN]
 if state['task'] is not None:
  connection.send_error(msg['id'],'busy','A config sync is already running.');return
 try:
  await start_sync(hass,state)
  connection.send_result(msg['id'],{'accepted':True})
 except Exception:connection.send_error(msg['id'],'sync_unavailable','Sync unavailable. Check that Core and the cluster are ready.')

@websocket_api.websocket_command({probatio.Required('type'):'desk_cluster/cameras'})
@websocket_api.async_response
async def cameras_command(hass,connection,msg):
 try:connection.send_result(msg['id'],await bridge('cameras'))
 except Exception:connection.send_error(msg['id'],'camera_unavailable','Camera placement unavailable; retry shortly.')

@websocket_api.websocket_command({probatio.Required('type'):'desk_cluster/camera_storage'})
@websocket_api.async_response
async def camera_storage_command(hass,connection,msg):
 from .camera_storage import camera_storage
 connection.send_result(msg['id'],camera_storage(hass))

async def pending_reminders(hass):
 reminder=PendingReminder()
 while True:
  try:
   value=await bridge('status');action=reminder.observe(value)
   if action=='notify':
    revision=value.get('checkpoint_revision')
    persistent_notification.async_create(hass,
     'Changes are saved on the active Core, but have not been synced to the recovery copy. '
     f'If that node fails, recovery uses revision r{revision}. '
     '[Open Cluster to sync config](/desk-cluster).',
     title='Configuration changes not synced',notification_id='desk_cluster_sync_pending')
   elif action=='dismiss':persistent_notification.async_dismiss(hass,'desk_cluster_sync_pending')
  except asyncio.CancelledError:raise
  except Exception:pass  # Keep an existing warning when the bridge is temporarily unavailable.
  await asyncio.sleep(5)

async def async_setup(hass,config):
 # Pinned native backup has a module-level exclusion list. Add only this
 # deployment's disposable playback cache, keeping upstream files unchanged.
 from homeassistant.components.backup.const import EXCLUDE_FROM_BACKUP
 for pattern in ('www/tapo_control','www/tapo_control/**'):
  if pattern not in EXCLUDE_FROM_BACKUP:EXCLUDE_FROM_BACKUP.append(pattern)
 hass.data[DOMAIN]={'task':None,'stage':'idle','error':None}
 from .camera_recordings import install as install_recordings
 install_recordings(hass)
 from .recording_view import RecordingView,HlsRecordingView
 hass.http.register_view(RecordingView(hass))
 hass.http.register_view(HlsRecordingView(hass))
 from .recording_sessions import RecordingSessionView
 hass.http.register_view(RecordingSessionView(hass))
 from .recording_thumbnails import ThumbnailView,ThumbnailScopeView
 hass.http.register_view(ThumbnailView(hass))
 hass.http.register_view(ThumbnailScopeView(hass))
 hass.http.register_view(Readiness(hass))
 await hass.http.async_register_static_paths([StaticPathConfig('/desk-cluster-assets/'+name,str(pathlib.Path(__file__).parent/name),False) for name in ('panel.js','camera-card.js','thumbnail-focus.js','recording-loading.svg')])
 # Content-hash cache key: assets have no Cache-Control, so a fixed ?v= kept
 # phones on a stale card after deploys.
 for name in ('camera-card.js','thumbnail-focus.js'):
  data=await hass.async_add_executor_job((pathlib.Path(__file__).parent/name).read_bytes)
  frontend.add_extra_js_url(hass,f'/desk-cluster-assets/{name}?v={hashlib.sha256(data).hexdigest()[:12]}')
 websocket_api.async_register_command(hass,thumbnail_scope_command)
 websocket_api.async_register_command(hass,recording_session_command)
 websocket_api.async_register_command(hass,cameras_command)
 websocket_api.async_register_command(hass,camera_storage_command)
 websocket_api.async_register_command(hass,status_command)
 websocket_api.async_register_command(hass,sync_command)
 await panel_custom.async_register_panel(hass,frontend_url_path='desk-cluster',
  webcomponent_name='desk-cluster-panel',sidebar_title='Cluster',sidebar_icon='mdi:server-network',
  module_url='/desk-cluster-assets/panel.js?v=1.2.0',require_admin=True)
 reminder=hass.async_create_background_task(pending_reminders(hass),'desk_cluster_pending_reminder')
 auto_sync=hass.async_create_background_task(automatic_sync(hass,hass.data[DOMAIN]),'desk_cluster_auto_sync')
 hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP,lambda _:reminder.cancel())
 hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP,lambda _:auto_sync.cancel())
 return True
