import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from profile_tcp_hotspots import thread_observation
from summarize_tcp_hotspots import role,lock_kind,summarize


class HotspotTests(unittest.TestCase):
    def test_thread_parser_counts_cpu_and_distinguishes_wait_from_wake(self):
        fields=['0']*25;fields[0]='S';fields[11]='12';fields[12]='34'
        stat='4 (worker thread) '+' '.join(fields)
        status='voluntary_ctxt_switches:\t5\nnonvoluntary_ctxt_switches:\t7\n'
        for syscall,expected in [('202 0x00001000 0x80 0 0','0x00001000'),('202 0x1000 0x81 0 0',None),('running',None)]:
            with patch.object(Path,'read_text',side_effect=[stat,status,syscall]):value=thread_observation(3,4)
            self.assertEqual(value['futex_wait'],expected)
            self.assertEqual((value['user_ticks'],value['system_ticks'],value['voluntary'],value['involuntary']),(12,34,5,7))

    def test_roles_and_addresses_do_not_confuse_idle_wait_and_io_mutex(self):
        self.assertEqual(role(3,4,['pthread_cond_wait','CThreadPool::ThreadFunc']),'business')
        self.assertEqual(role(3,3,['pthread_mutex_lock']),'io_loop')
        self.assertEqual(lock_kind('0x00001000',{'io':'0x1000'}),'io')
        self.assertEqual(lock_kind('0x4000',{'connection_io@0x4000':'0x4000'}),'connection_io')
        self.assertEqual(lock_kind('0x2000',{'idle_condition_1':'0x2000'}),'idle_condition')
        self.assertEqual(lock_kind('0x3000',{'io':'0x1000'}),'other_futex')

    def test_cpu_intervals_crossing_debugger_pause_are_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            def write(name,data):(root/name).write_text(json.dumps(data))
            write('context.json',{'workers':[{'pid':3}]})
            write('load.json',{'result':{'successful':2000000},'allocation':{'measurement_started_boottime_sec':1,'measurement_finished_boottime_sec':4}})
            stack={'boottime_sec':1.5,'inferiors':[{'pid':3,'locks':{'io':'0x1000','idle_condition_0':'0x2000'},'threads':[{'tid':4,'frames':['CThreadPool::ThreadFunc'],'futex_wait':'0x1000'}]}]}
            (root/'stacks.jsonl').write_text(json.dumps(stack)+'\n')
            rows=[]
            for stamp,ticks in [(1,0),(2,10),(3,30),(4,40)]:
                rows.append({'began_boottime_sec':stamp,'boottime_sec':stamp,'threads':[{'pid':3,'tid':4,'state':'S','user_ticks':ticks,'system_ticks':0,'voluntary':0,'involuntary':0,'futex_wait':'0x1000'}]})
            write('observations.json',{'clock_ticks':100,'debugger_pauses':[{'begin':2.4,'end':2.6}],'samples':rows})
            result=summarize(root)
            self.assertEqual(result['observed_nonpause_seconds'],2)
            self.assertEqual(result['thread_cpu_roles']['business']['user_ticks'],20)
            self.assertEqual(result['mean_business_io_waiters'],1)
