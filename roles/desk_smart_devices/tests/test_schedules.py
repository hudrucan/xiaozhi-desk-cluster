"""Synthetic timer replies and guarded sockets only; never contact a device."""
import pathlib
import socket
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'files'))
import magic_home_driver as m
from toggle_contract import schedules


REAL=bytes.fromhex(  # 2026-12-03 .8 E0 06 reply; matches the six Surplife app schedules.
    'b0b1b2b3000101010080e00601f0130000fe0ee00100a10f16460000015f90000002f0080000fe0ee00100a16c103c0000057e40'
    '000003f0091e00fe0ee00100a10000640000' '02bf20000004f0150000fe0ee001002400000000' '00057e40000005f00d0000fe0ee00100a169290f'
    '000002bf20000006f0100000fe0ee00100a11e094b000002bf200000e2')


def frame(records=()):
    inner=b'\xe0\x06'+b''.join(records)
    raw=bytes([0xb0,0xb1,0xb2,0xb3,0,1,1,1,len(inner)>>8,len(inner)&255])+inner
    return raw+bytes([sum(raw)&255])


def slot(n=1,active=0xf0,hour=7,minute=30,repeat=0xfe,action=0xa1,params=(0x5a,100,40)):
    if active==0:return bytes([n,0,0,0,0,0,0])
    return bytes([n,active,hour,minute,0,repeat,0x0e,0xe0,1,0,action,*params])+bytes(10-len(params))


class Wire:
    def __init__(self,parts):self.parts=list(parts);self.sent=[];self.closed=False;self.timeouts=[]
    def __enter__(self):return self
    def __exit__(self,*args):self.closed=True
    def connect(self,address):assert address==('127.0.0.1',5577)
    def settimeout(self,value):assert 0<value<=.8;self.timeouts.append(value)
    def sendall(self,raw):
        assert raw in (bytes.fromhex('818a8b96'),m.TIMER_QUERY), 'Schedule path must never write'
        self.sent.append(raw)
    def recv(self,n):
        part=self.parts.pop(0) if self.parts else b''
        if isinstance(part,Exception):raise part
        if len(part)>n:self.parts.insert(0,part[n:]);part=part[:n]
        return part


class Schedules(unittest.TestCase):
    def driver(self):return m.MagicHome({'model':'AK001-ZJ21413','ip':'127.0.0.1'},{})
    def test_query_is_framed_e006_read_never_e005_write(self):
        self.assertEqual(m.TIMER_QUERY.hex(),'b0b1b2b30001010100' '02e006b1')
    def test_real_reply_decodes_all_six_app_schedules(self):
        rows=m.decode_timers(REAL)
        self.assertEqual([(r['at'],r['type'],r.get('brightness')) for r in rows],[
            ('08:00','color',60),('09:30','color',100),('13:00','color',15),
            ('16:00','color',75),('19:00','color',70),('21:00','off',None)])
        self.assertTrue(all(r['enabled'] and r['repeat']=='daily' for r in rows))
        self.assertEqual(rows[1]['color'],'#FFFFFF');self.assertEqual(rows[5]['action'],'off')
        self.assertEqual(rows[0]['action'],'on')
        out=schedules({'timers':rows});self.assertEqual(out['schedule_status'],'local_fields')
        self.assertEqual((out['timers'][1]['color'],out['timers'][1]['brightness']),('#FFFFFF',100))
        self.assertNotIn('slot',out['timers'][0])
    def test_empty_disabled_weekdays_and_scene_slots(self):
        rows=m.decode_timers(frame([slot(1,active=0),slot(2,active=0x0f,repeat=0x82,action=0x23,params=()),
                                    slot(3,repeat=0x3e,action=0x29,params=()),slot(4,repeat=0,action=0x24,params=())]))
        self.assertEqual([(r['slot'],r['type'],r['repeat'],r['enabled']) for r in rows],[
            (2,'on','Mon,Sun',False),(3,'scene','weekdays',True),(4,'off','once',True)])
        self.assertEqual(m.decode_timers(frame()),[])
    def test_integrity_bounds_and_malformed_slot(self):
        good=frame([slot()])
        for raw in (good[:-1],good+b'X',good[:-1]+bytes([good[-1]^1]),bytes([0x81])+good[1:],b'X'*88):
            with self.assertRaises(ValueError):m.decode_timers(raw)
        for bad in (slot(hour=24),slot(minute=60),slot(repeat=1),slot(n=7),slot(params=(181,0,0)),slot(params=(0,101,0)),slot()+slot()):
            with self.assertRaises(ValueError):m.decode_timers(frame([bad]))
    def test_cache_queries_once_per_five_minutes_and_expires_on_error(self):
        d=self.driver();clock=[100.];wire=Wire([frame([slot()])]);failed=Wire([socket.timeout()])
        with patch.object(m.time,'monotonic',side_effect=lambda:clock[0]),patch.object(m.socket,'socket',side_effect=[wire,failed]) as factory:
            d.refresh_schedules(lambda:3)
            self.assertEqual(wire.sent,[m.TIMER_QUERY]);self.assertTrue(wire.closed)
            for now in (101,150,399.9):clock[0]=now;d.refresh_schedules(lambda:3)
            self.assertEqual(factory.call_count,1);self.assertEqual(len(d.metadata['power']['timers']),1)
            clock[0]=400.;d.refresh_schedules(lambda:3)
            self.assertEqual(factory.call_count,2);self.assertEqual(d.metadata,{'power':{}});self.assertTrue(failed.closed)
            clock[0]=699.;d.refresh_schedules(lambda:3);self.assertEqual(factory.call_count,2)
    def test_optional_timeout_truncation_and_corruption_keep_power_available(self):
        reply=bytes.fromhex('810623611301a895830004005a3d')
        for optional in ([socket.timeout()],[b''],[b'X'*88],[REAL[:50]]):
            with self.subTest(optional=optional):
                d=self.driver();state=Wire([reply]);timers=Wire(optional)
                with patch.object(m.socket,'socket',side_effect=[state,timers]):value=d.read('power',lambda:3)
                self.assertTrue(value['on']);self.assertEqual(d.metadata,{'power':{}})
                self.assertEqual(state.sent,[m.QUERY]);self.assertEqual(timers.sent,[m.TIMER_QUERY]);self.assertTrue(timers.closed)
    def test_budget_rechecked_before_schedule_bytes_and_small_budget_skips(self):
        d=self.driver()
        d.metadata={'power':{'timers':[{'type':'on'}]}}
        with patch.object(m.socket,'socket',side_effect=AssertionError('No schedule socket')):
            d.refresh_schedules(lambda:.2)
        self.assertEqual(d.metadata,{'power':{}})
        wire=Wire([]);calls=[0]
        def budget():
            calls[0]+=1
            if calls[0]>=3:raise ValueError('Ownership revoked')
            return 3
        with patch.object(m.socket,'socket',return_value=wire):d.refresh_schedules(budget)
        self.assertEqual(wire.sent,[]);self.assertTrue(wire.closed)
    def test_partial_receives_and_successful_empty_table_are_distinct_from_unavailable(self):
        raw=frame();wire=Wire([raw[:2],raw[2:50],raw[50:]])
        d=self.driver()
        with patch.object(m.socket,'socket',return_value=wire):d.refresh_schedules(lambda:3)
        self.assertEqual(schedules(d.metadata['power']),dict(timers=[],timers_scope='device',schedule_status='local_fields'))
        self.assertEqual(schedules({}),dict(schedule_status='not_available_local'))
