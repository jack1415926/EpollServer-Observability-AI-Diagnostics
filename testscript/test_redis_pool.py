"""Pool experiments keep business threads and load fixed and verify real socket ownership."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from unittest.mock import patch

import benchmark_monitor_overhead as bench


class RedisPoolTests(unittest.TestCase):
    def test_actual_request_budget_matches_pool_and_thread_screen_contract(self):
        for pool,thread,expected in ((True,False,5000),(False,True,5000),(False,False,10000)):
            args=Namespace(smoke=False,pool_screen=pool,thread_screen=thread)
            self.assertEqual(bench.measurement_requests_per_client(args),expected)
            args.smoke=True
            self.assertEqual(bench.measurement_requests_per_client(args),100)

    def test_private_configuration_changes_only_pool_size(self):
        source='RedisPoolSize = 999\nMysqlPassword = retained-secret\n'
        baseline=bench.configure(source,18080,'full',True)
        for size in (4,20):
            candidate=bench.configure(source,18080,'full',True,120,size)
            self.assertEqual(candidate,baseline.replace('RedisPoolSize = 10',f'RedisPoolSize = {size}'))
            self.assertEqual(candidate.count('RedisPoolSize = '),1)
            self.assertIn('ProcMsgRecvWorkThreadCount = 120',candidate)
        for size in (0,-1):
            with self.assertRaises(ValueError):bench.configure(source,18080,'full',True,120,size)

    def test_pool_order_and_screen_do_not_become_formal_results(self):
        order=bench.thread_comparison_order([10,20,4],True)
        self.assertEqual(order,[(10,False),(20,False),(4,False),(4,True),(20,True),(10,True)])
        runs=[{'optimization':f'pool_{size}','redis_rate_limit_enabled':enabled,'successful':1000000,
               'failed':0,'not_attempted':0,'qps':100,'latency_ms':{'p95':5}} for size,enabled in order]
        labels=('pool_10','pool_20','pool_4')
        result=bench.summarize_optimization(runs,labels,1,1000000)
        self.assertEqual(result['pool_20_vs_pool_10']['redis_on']['qps_change_percent'],0)
        with self.assertRaises(ValueError):bench.summarize_optimization(runs,labels)
        self.assertEqual(len(bench.thread_comparison_order([10,20])),12)

    def test_invalid_cli_combinations_fail_before_resources(self):
        for args,message in [(['--redis-pool-size','0'],'Redis pool size must be positive'),
            (['--pool-sizes','10','20','--thread-counts','120','8'],'cannot change pools and threads'),
            (['--pool-screen'],'--pool-screen requires --pool-sizes'),
            (['--pool-sizes','10','20'],'pool comparison requires Redis comparison')]:
            run=subprocess.run([sys.executable,str(Path(bench.__file__)),'--report','not-opened.json',*args],
                text=True,capture_output=True,timeout=10)
            self.assertNotEqual(run.returncode,0)
            self.assertIn(message,run.stderr)

    def test_connection_count_filters_target_state_and_worker_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'net').mkdir();(root/'net/tcp').write_text('header\n'+
                '0: 0100007F:1000 0100007F:18EB 01 0 0 0 0 0 101\n'+
                '1: 0100007F:1001 0100007F:18EB 01 0 0 0 0 0 102\n'+
                '2: 0100007F:1002 0100007F:18EB 06 0 0 0 0 0 103\n'+
                '3: 0100007F:1003 0100007F:0CEA 01 0 0 0 0 0 104\n')
            for pid,inodes in ((11,[101,101,103,104]),(12,[102])):
                fd=root/str(pid)/'fd';fd.mkdir(parents=True)
                for n,inode in enumerate(inodes):(fd/str(n)).symlink_to(f'socket:[{inode}]')
            def fixture(name):return root/str(name).removeprefix('/proc/')
            with patch.object(bench,'Path',side_effect=fixture):
                self.assertEqual(bench.redis_connection_counts([11,12]),{'11':1,'12':1})
