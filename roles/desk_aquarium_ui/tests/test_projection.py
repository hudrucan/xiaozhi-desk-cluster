import importlib.util
import pathlib
import unittest
spec=importlib.util.spec_from_file_location('aquarium_ui',pathlib.Path(__file__).parents[1]/'files/service.py')
a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)
class Projection(unittest.TestCase):
 def test_owner_only_projection_no_per_device_owner_or_private_fields(self):
  c={'node':'deskb2x','devices':[{'id':'uv','name':'UV'}]}
  row={'device':'uv','owner':'deskb1x','state':'available','available':True,'observed_at':100,'observed':{'power':True},'metadata':{'power':{'schedule_status':'cloud','schedule_updated_at':100,'timers':[{'enabled':True,'at':'08:00','action':'on','token':'secret'}]}},'key':'secret'}
  v=a.project(c,{'deskb1x':{'devices':[row]}},101)
  self.assertEqual(v['devices'][0]['state'],'On');self.assertNotIn('owner',v['devices'][0]);self.assertNotIn('secret',str(v));self.assertEqual(len(v['devices'][0]['timers']),1)
  self.assertEqual(a.project(c,{'deskb1x':{'devices':[row]}},120)['devices'][0]['state'],'Stale')
  self.assertEqual(a.project(c,{},101)['devices'][0]['state'],'Unavailable')
  other=dict(row,owner='deskb3x')
  self.assertEqual(a.project(c,{'deskb1x':{'devices':[row]},'deskb3x':{'devices':[other]}},101)['devices'][0]['state'],'Owner conflict')
 def test_standby_never_fetches_and_loss_discards_result(self):
  calls=[];c={'vip':'192.168.1.186','members':[{'id':'deskb1x','private':'10.10.10.11'}],'node':'deskb1x','devices':[]}
  x=a.Collector(c,lambda vip:False,lambda url:calls.append(url));x.collect();self.assertEqual(calls,[]);self.assertEqual(x.snapshot(),{})
  owners=iter([True,False]);x=a.Collector(c,lambda vip:next(owners),lambda url:{'devices':[]});x.collect();self.assertEqual(x.value,{})

 def test_reported_light_presets_keep_colors_and_brightness_without_private_fields(self):
  config={'node':'deskb2x','devices':[{'id':'bar_light','name':'Bar light'}]}
  timers=[{'at':'08:00','type':'color','action':'on','repeat':'daily','enabled':True,'color':'#123456','brightness':23,'token':'private'},
          {'at':'21:00','type':'off','action':'off','repeat':'daily','enabled':True},
          {'at':'12:00','enabled':False,'color':'red;bad','brightness':101}]
  row={'device':'bar_light','owner':'deskb1x','state':'available','available':True,'observed_at':100,
       'observed':{'power':{'on':True}},'metadata':{'power':{'timers':timers,'schedule_status':'local_fields'}}}
  result=a.project(config,{'deskb1x':{'devices':[row]}},101)['devices'][0]['timers']
  self.assertEqual(result[0]['color'],'#123456');self.assertEqual(result[0]['brightness'],23)
  self.assertNotIn('private',str(result));self.assertEqual(result[1]['action'],'off')
  self.assertNotIn('color',result[2]);self.assertNotIn('brightness',result[2])
  row['metadata']['power']['timers']=[]
  self.assertEqual(a.project(config,{'deskb1x':{'devices':[row]}},101)['devices'][0]['timers'],[])
