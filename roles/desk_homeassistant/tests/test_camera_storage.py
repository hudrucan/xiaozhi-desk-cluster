import importlib.util,pathlib,types,unittest
p=pathlib.Path(__file__).resolve().parents[1]/'files/desk_cluster/camera_storage.py'
spec=importlib.util.spec_from_file_location('camera_storage',p);storage=importlib.util.module_from_spec(spec);spec.loader.exec_module(storage)
class Storage(unittest.TestCase):
 def test_insertion_and_removal_follow_native_poll_without_config_changes(self):
  runtime={'camData':{'sdCardData':[{'status':'offline'}]},'coordinator':types.SimpleNamespace(last_update_success=True)}
  entries=[types.SimpleNamespace(entry_id=str(n),data={'ip_address':f'192.168.1.{n}'}) for n in (160,161,163)]
  hass=types.SimpleNamespace(config_entries=types.SimpleNamespace(async_entries=lambda _:entries),data={'tapo_control':{str(n):runtime for n in (160,161,163)}})
  for state,expected in [('offline','absent'),('normal','ready'),('offline','absent'),('unformatted','needs_attention'),('formatting','needs_attention'),('normal','ready')]:
   runtime['camData']['sdCardData'][0]['status']=state
   self.assertEqual(set(storage.camera_storage(hass).values()),{expected})
 def test_unreachable_and_failed_metadata_do_not_claim_card_is_missing(self):
  for runtime in (None,{}, {'camData':False},{'camData':{'sdCardData':[]}}, {'camData':{'sdCardData':[{'status':'mystery'}]}}, {'camData':{'sdCardData':[{'status':'offline'}]},'coordinator':types.SimpleNamespace(last_update_success=False)}):
   self.assertEqual(storage.storage_state(runtime),'unknown')
if __name__=='__main__':unittest.main()

class Isolation(unittest.TestCase):
 def test_malformed_camera_runtime_does_not_hide_other_sd_cards(self):
  entries=[types.SimpleNamespace(entry_id=str(n),data={'ip_address':f'192.168.1.{n}'}) for n in (160,161,163)]
  entries.insert(0,types.SimpleNamespace(data=None,entry_id='broken'))
  runtimes={'160':{'coordinator':object()},'161':{'camData':{'sdCardData':[{'status':'normal'}]}},'163':{'camData':{'sdCardData':[{'status':'offline'}]}}}
  hass=types.SimpleNamespace(config_entries=types.SimpleNamespace(async_entries=lambda _:entries),data={'tapo_control':runtimes})
  self.assertEqual(storage.camera_storage(hass),{'tapo_c222_160':'unknown','tapo_c222_161':'ready','tapo_c222_163':'absent'})
