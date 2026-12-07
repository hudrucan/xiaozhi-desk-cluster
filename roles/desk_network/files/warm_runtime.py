#!/usr/bin/env python3
"""Pinned native import preloader; only leased children may open the live database.

The host writes a root-owned, read-only mounted deadline. The single-threaded
parent never runs main(), serves HTTP or retains a SQLite handle. Each activation
forks pristine imports, starts fresh PHP/cron, and all three process groups are
killed on expiry. No process/database snapshot is restored into a running child.
"""
import ctypes,json,math,os,pathlib,re,select,signal,struct,subprocess,sys,time,threading
CONTROL=pathlib.Path('/run/desk-network-warm/control.json')
STATUS=pathlib.Path('/tmp/desk-warm-status.json')
def clock():return time.clock_gettime(time.CLOCK_BOOTTIME)
def load(path=CONTROL):
 # Parse the root-owned deadline file; None for anything unreadable or malformed.
 try:
  if path.stat().st_size>1024:return None
  v=json.loads(path.read_text())
  if not isinstance(v,dict) or not re.fullmatch('[a-f0-9]{32}',v.get('generation','')):return None
  until=v.get('until')
  if type(until) not in (int,float) or not math.isfinite(until):return None
  return v['generation'],until
 except (OSError,ValueError,TypeError):return None

def authorized(loaded,now):
 # The deadline is always judged against the current clock, never cached.
 if loaded is None:return None
 generation,until=loaded
 return generation if now<until<=now+11 else None

def request(path=CONTROL,now=None):
 loaded=load(path);now=clock() if now is None else now
 return authorized(loaded,now)

class ControlReader:
 """request() for the poll loop: re-parse only when the file changed, or at least once per max_age.

 The host publishes control.json by atomic rename, so a new write is a new inode/mtime. The age
 bound limits any stat collision to one second; expiry is still checked on every call."""
 def __init__(self,path=CONTROL,max_age=1.,monotonic=time.monotonic):
  self.path,self.max_age,self.monotonic=path,max_age,monotonic;self.key=None;self.loaded=None;self.at=0.
 def __call__(self,now=None):
  try:st=self.path.stat();key=(st.st_ino,st.st_mtime_ns,st.st_size)
  except OSError:self.key=None;return None
  tick=self.monotonic()
  if key!=self.key or tick-self.at>=self.max_age:self.loaded=load(self.path);self.key=key;self.at=tick
  return authorized(self.loaded,clock() if now is None else now)

class ControlWake:
 """Wake on atomic permit replacement, child exit, signal, or BOOTTIME expiry."""
 def __init__(self,path):
  self.fd=-1
  self.r,self.w=os.pipe2(os.O_NONBLOCK|os.O_CLOEXEC)
  self.previous=signal.set_wakeup_fd(self.w,warn_on_full_buffer=False)
  self.child=signal.signal(signal.SIGCHLD,lambda *_:None)
  libc=ctypes.CDLL(None,use_errno=True)
  fd=libc.inotify_init1(os.O_NONBLOCK|os.O_CLOEXEC)
  # IN_CLOSE_WRITE | IN_MOVED_TO | IN_DELETE | IN_DELETE_SELF | IN_MOVE_SELF.
  if fd>=0:
   if libc.inotify_add_watch(fd,os.fsencode(path.parent),0x0ecc)>=0:self.fd=fd
   else:os.close(fd)

 def wait(self,deadline=None):
  # Audit the mount even with no event. A lost watch degrades to the old 100 ms
  # cadence; an active permit always wakes no later than its own expiry.
  timeout=1. if self.fd>=0 else .1
  if deadline is not None:timeout=min(timeout,max(0.,deadline-clock()))
  ready,_,_=select.select([self.r,self.fd] if self.fd>=0 else [self.r],[],[],timeout)
  if self.r in ready:
   try:os.read(self.r,65536)
   except BlockingIOError:pass
  if self.fd in ready:
   try:
    raw=os.read(self.fd,65536);at=0
    while at+16<=len(raw):
     _,mask,_,size=struct.unpack_from('iIII',raw,at)
     if mask&0xec00: # overflow, unmount, ignored, moved/deleted watched directory
      os.close(self.fd);self.fd=-1;break
     at+=16+size
   except BlockingIOError:pass
   return True
  return False

 def close(self):
  signal.set_wakeup_fd(self.previous)
  signal.signal(signal.SIGCHLD,self.child)
  for fd in (self.fd,self.r,self.w):
   if fd>=0:os.close(fd)

def publish(value,path=STATUS):
 tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(value));os.chmod(tmp,0o600);os.replace(tmp,path)

def assert_pristine(proc=pathlib.Path('/proc')):
 if threading.active_count()!=1 or len(list((proc/'self/task').iterdir()))!=1:raise RuntimeError('Preload must be single threaded')
 for fd in (proc/'self/fd').iterdir():
  try:target=os.readlink(fd)
  except FileNotFoundError:continue
  if re.search(r'/app\.db(?:-wal|-shm)?(?: \(deleted\))?$',target):raise RuntimeError('Preload retained a live SQLite handle')

def preload():
 sys.path[:0]=['/app','/app/server','/app/server/plugins']
 # The upstream import logs eagerly start an asynchronous writer. Silence only
 # the preload phase; children inherit the original logger with an empty queue.
 import logger
 original=logger.file_print;logger.file_print=lambda *args:None
 try:import server.__main__ as native
 finally:logger.file_print=original
 assert_pristine()
 import api
 from api_read_cache import install
 install(api)
 if os.getenv('DESK_NETWORK_PASSIVE_DISCOVERY')=='1':
  from passive_discovery import install as install_discovery
  return install_discovery(native,request)
 return native.main

def live_group(group,proc=pathlib.Path('/proc')):
 for entry in proc.iterdir():
  if not entry.name.isdigit():continue
  try:
   fields=(entry/'stat').read_text().split(') ',1)[1].split()
   if int(fields[2])==group and fields[0] not in ('Z','X'):return True
  except (OSError,ValueError,IndexError):pass
 return False

def child_running(pid):
 # Observe only our direct child, without reaping it or walking /proc. The
 # complete process-group check is retained in stop() to fence descendants.
 try:return os.waitid(os.P_PID,pid,os.WEXITED|os.WNOHANG|os.WNOWAIT) is None
 except ChildProcessError:return False

def reap():
 while True:
  try:
   if os.waitpid(-1,os.WNOHANG)[0]==0:return
  except ChildProcessError:return

def stop(groups):
 for group in groups:
  try:os.killpg(group,signal.SIGKILL)
  except ProcessLookupError:pass
 deadline=time.monotonic()+1
 while True:
  reap()
  if not any(live_group(group) for group in groups):return
  if time.monotonic()>deadline:raise RuntimeError('Writer group did not stop')
  time.sleep(.02)

def clean_api(root=pathlib.Path('/tmp/api')):
 # Clear derived memory files only, after all database writers have exited.
 # Fresh main() will regenerate them from the restored certified checkpoint.
 for path in root.iterdir():
  if path.is_file() and path.suffix=='.json':path.unlink()
 restart=pathlib.Path('/tmp/backend_restart_pending');restart.unlink(missing_ok=True)

def launch(native_main,wake=None):
 assert_pristine()
 pid=os.fork()
 if pid==0:
  try:
   os.setpgid(0,0)
   if wake is not None:wake.close()
   signal.signal(signal.SIGTERM,signal.SIG_DFL);signal.signal(signal.SIGINT,signal.SIG_DFL)
   native_main()
  finally:os._exit(1)
 try:os.setpgid(pid,pid)
 except (ProcessLookupError,PermissionError):pass
 return pid

def main():
 # Reap orphaned plugin/PHP descendants after stopping their entire groups.
 if ctypes.CDLL(None).prctl(36,1,0,0,0)!=0:raise RuntimeError('Subreaper unavailable')
 stopped=[False]
 for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stopped.__setitem__(0,True))
 started=clock();publish({'state':'preloading','parent':os.getpid()})
 native_main=preload();seconds=round(clock()-started,3)
 groups=[];generation=None;php=cron=None;activations=0;failed=None
 control=ControlReader();wake=ControlWake(CONTROL)
 def status(state):
  publish({'state':state,'generation':generation,'parent':os.getpid(),'groups':groups,'preload_seconds':seconds,'activations':activations})
 status('inactive')
 try:
  while not stopped[0]:
   desired=control()
   # A crashing native child must not be restarted repeatedly under the same
   # activation. Withdraw readiness and let the controller replace the canary.
   if groups and (not child_running(groups[0]) or php.poll() is not None or cron.poll() is not None):
    failed=generation;desired=None
   if desired!=generation or (desired is None and groups):
    if groups:stop(groups);groups=[];php=cron=None;clean_api()
    generation=None;status('inactive')
    if desired and desired!=failed and request()==desired:
     clean_api();groups.append(launch(native_main,wake))
     php_args=['/usr/sbin/php-fpm83','-y',os.environ['PHP_FPM_CONFIG_FILE'],'-F']
     if os.getuid()==0:php_args.append('-R')
     php=subprocess.Popen(php_args,start_new_session=True);groups.append(php.pid)
     cron=subprocess.Popen(['supercronic','--quiet',os.environ['SYSTEM_SERVICES_CONFIG_CRON']+'/crontab'],start_new_session=True);groups.append(cron.pid)
     generation=desired;activations+=1;status('active')
   reap()
   if stopped[0]:break
   if wake.wait(control.loaded[1] if desired and control.loaded else None):control.key=None
 finally:
  wake.close()
  if groups:stop(groups)
  generation=None;groups=[];status('inactive')
if __name__=='__main__':main()
