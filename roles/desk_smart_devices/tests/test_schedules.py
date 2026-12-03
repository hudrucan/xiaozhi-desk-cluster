"""Synthetic timer replies and guarded sockets only; never contact a device."""
import pathlib
import socket
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'files'))
import magic_home_driver as m
from toggle_contract import schedules


def frame(slots=()):
    raw=b'\x0f\x22'+b''.join(slots)+b'\0'*14*(6-len(slots))+b'\x0f'
    return raw+bytes([sum(raw)&255])


def slot(active=0xf0,year=0,month=0,day=0,hour=7,minute=30,repeat=0xfe,mode=0x61,on=0xf0):
    return bytes([active,year,month,day,hour,minute,0,repeat,mode,100,50,25,0,on])


class Wire:
    def __init__(self,parts):self.parts=list(parts);self.sent=[];self.closed=False;self.timeouts=[]
    def __enter__(self):return self
    def __exit__(self,*args):self.closed=True
    def connect(self,address):assert address==('127.0.0.1',5577)
    def settimeout(self,value):assert 0<value<=.8;self.timeouts.append(value)
    def sendall(self,raw):
        assert raw in (bytes.fromhex('818a8b96'),bytes.fromhex('222a2b0f86')), 'Schedule path must never write'
        self.sent.append(raw)
    def recv(self,n):
        part=self.parts.pop(0) if self.parts else b''
        if isinstance(part,Exception):raise part
        assert len(part)<=n
        return part


class Schedules(unittest.TestCase):
    def driver(self):return m.MagicHome({'model':'AK001-ZJ21413','ip':'127.0.0.1'},{})
    def test_six_slots_dates_weekdays_modes_and_disabled(self):
        rows=m.decode_timers(frame([slot(),slot(on=0x0f,hour=22),slot(repeat=0x3e,mode=0xa1),slot(repeat=0xc0,mode=0xa2),slot(repeat=0x82,active=0x0f),slot(repeat=0,year=26,month=12,day=3)]))
        self.assertEqual(len(rows),6)
        self.assertEqual(rows[0],dict(type='on',at='07:30',repeat='daily',enabled=True))
        self.assertEqual(rows[1]['type'],'off');self.assertEqual(rows[2]['type'],'on_sunrise');self.assertEqual(rows[3]['repeat'],'weekend')
        self.assertEqual(rows[4]['repeat'],'Mon,Sun');self.assertFalse(rows[4]['enabled'])
        self.assertEqual(rows[5]['at'],'2026-12-03 07:30');self.assertEqual(rows[5]['repeat'],'none')
        self.assertEqual(m.decode_timers(frame()),[])
        out=schedules({'timers':rows});self.assertEqual(out['schedule_status'],'local_fields');self.assertEqual(out['timers_scope'],'device')
        if len(out['timers'])<6:self.assertTrue(out['timers_truncated'])
    def test_real_readonly_reply_preserves_disabled_slots_and_omits_unused(self):
        # 2026-12-03 .8 query: two disabled schedules and four 0f/zero slots.
        raw=bytes.fromhex('0f220f000000100000fe0000000000f00f000000150000fe00000000000f0f000000000000000000000000000f000000000000000000000000000f000000000000000000000000000f0000000000000000000000000000ab')
        self.assertEqual(m.decode_timers(raw),[
            dict(type='on_default',at='16:00',repeat='daily',enabled=False),
            dict(type='off',at='21:00',repeat='daily',enabled=False)])
    def test_integrity_bounds_and_malformed_slot(self):
        good=frame([slot()])
        for raw in (good[:-1],good+b'X',good[:-1]+bytes([good[-1]^1]),bytes([0x81])+good[1:]):
            with self.assertRaises(ValueError):m.decode_timers(raw)
        for bad in (slot(hour=24),slot(minute=60),slot(repeat=1),slot(on=0),slot(active=3),slot(repeat=0,month=13,day=1)):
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
        for optional in ([socket.timeout()],[b''],[b'X'*88]):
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
