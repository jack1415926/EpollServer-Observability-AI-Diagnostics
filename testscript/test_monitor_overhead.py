"""Workload identity, acceptance arithmetic and failure retention; no performance load."""
from pathlib import Path
import copy
import socket
import sys
import tempfile
import threading
import unittest
from argparse import Namespace
from unittest.mock import Mock, patch

import benchmark_monitor_overhead as benchmark


class MonitorOverheadTests(unittest.TestCase):
    def test_explicit_request_budget_keeps_smoke_small_and_defaults_compatible(self):
        for concurrency in (100,200,400):
            args=Namespace(smoke=False,requests_per_client=500000//concurrency)
            self.assertEqual(concurrency*benchmark.measurement_requests_per_client(args),500000)
            args.smoke=True
            self.assertEqual(benchmark.measurement_requests_per_client(args),100)
        self.assertEqual(benchmark.measurement_requests_per_client(Namespace(smoke=False)),10000)
        for value in (0,-1,True,2.5):
            with self.assertRaises(ValueError):
                benchmark.measurement_requests_per_client(Namespace(smoke=False,requests_per_client=value))

    def test_variable_concurrency_allocation_checks_real_total_and_worker_counts(self):
        for concurrency,counts in [(100,{'1':25,'2':25,'3':25,'4':25}),
                                   (400,{'1':98,'2':102,'3':100,'4':100})]:
            metadata={'load_concurrency':concurrency,'workers':[{'pid':int(pid)} for pid in counts]}
            allocation={**benchmark.allocation_bounds(concurrency,4,2),
                'preparation_verified_counts':counts,
                'verified_counts':{phase:dict(counts) for phase in ('before_warmup','after_warmup','after_measurement')},
                'workers':{pid:{'connections':n,'attempted':n*5,'successful':n*5,'failed':0,'warmup_successful':n*3} for pid,n in counts.items()}}
            benchmark.validate_allocation(allocation,metadata,5,3,2)
            wrong=copy.deepcopy(metadata);wrong['load_concurrency']=200
            with self.assertRaises(ValueError):benchmark.validate_allocation(allocation,wrong,5,3,2)

    def test_expanded_cpu_ranges_are_explicit_and_validated(self):
        self.assertEqual(benchmark.cpu_range_ids('0-11'),set(range(12)))
        self.assertEqual(benchmark.cpu_range_ids('8-11'),{8,9,10,11})
        for value in ('3-0','bad','0-3,5-7'):
            with self.assertRaises(ValueError):benchmark.cpu_range_ids(value)

    def test_async_dispatch_samples_do_not_double_redis_requests(self):
        worker={'timings':{stage:{'sample_count_total':24,'invalid_total':0}
                           for stage in ('queue_wait','processing')}}
        worker['timings']['redis_rate_limit']={'sample_count_total':12,'invalid_total':0}
        self.assertTrue(benchmark.timing_samples_match(worker,12,True,True))
        self.assertFalse(benchmark.timing_samples_match(worker,12,True,False))
        self.assertFalse(benchmark.timing_samples_match(worker,12,True,True,event_submit=True))
        worker['timings']['redis_rate_limit']['sample_count_total']=24
        self.assertFalse(benchmark.timing_samples_match(worker,12,True,True))
        worker['timings']['redis_rate_limit']['sample_count_total']=12
        worker['timings']['processing']['invalid_total']=1
        self.assertFalse(benchmark.timing_samples_match(worker,12,True,True))
        for stage in ('queue_wait','processing'):
            worker['timings'][stage]={'sample_count_total':12,'invalid_total':0}
        self.assertTrue(benchmark.timing_samples_match(worker,12,True,True,event_submit=True))

    def test_disabled_redis_keeps_one_dispatch_and_null_redis_samples(self):
        worker={'timings':{stage:{'sample_count_total':10,'invalid_total':0}
                           for stage in ('queue_wait','processing')}}
        worker['timings']['redis_rate_limit']={'sample_count_total':None,'reason':'disabled'}
        self.assertTrue(benchmark.timing_samples_match(worker,10,False,True))
        worker['timings']['processing']['sample_count_total']=20
        self.assertFalse(benchmark.timing_samples_match(worker,10,False,True))

    def test_range_acceptance_checks_all_phases_and_actual_request_counts(self):
        counts = {'1': 49, '2': 51, '3': 50, '4': 50}
        metadata = {'workers': [{'pid': int(pid)} for pid in counts]}
        allocation = {**benchmark.allocation_bounds(200, 4, 2), 'preparation_verified_counts': counts,
                      'verified_counts': {phase: dict(counts) for phase in
                                         ('before_warmup', 'after_warmup', 'after_measurement')},
                      'workers': {pid: {'connections': n, 'attempted': n * 10, 'successful': n * 10,
                                        'failed': 0, 'warmup_successful': n * 3} for pid, n in counts.items()}}
        benchmark.validate_allocation(allocation, metadata, 10, 3, 2)
        for defect in ('changed', 'missing', 'requests', 'warmup', 'bounds'):
            broken = copy.deepcopy(allocation)
            if defect == 'changed':
                broken['verified_counts']['after_measurement'].update({'1': 50, '3': 49})
            elif defect == 'missing':
                del broken['verified_counts']['after_warmup']
            elif defect == 'requests':
                broken['workers']['1']['successful'] = 500
            elif defect == 'warmup':
                broken['workers']['1']['warmup_successful'] -= 1
            else:
                broken['max_connections_per_worker'] = 52
            with self.subTest(defect=defect), self.assertRaises(ValueError):
                benchmark.validate_allocation(broken, metadata, 10, 3, 2)

    def test_matched_config_only_changes_snapshot_switch(self):
        source = 'MysqlPassword = retained-secret\nWorkerProcesses = 1\n'
        configs = [benchmark.configure(source, 18080, mode) for mode in ('off', 'snapshot', 'full', 'collector', 'events')]
        self.assertEqual(configs[1], configs[2])
        self.assertEqual(configs[1], configs[3])
        self.assertEqual(configs[1], configs[4])
        self.assertEqual(configs[0].replace('WorkerSnapshotEnable = 0', 'WorkerSnapshotEnable = 1'), configs[1])
        for config in configs:
            for line in ('WorkerProcesses = 4', 'ProcMsgRecvWorkThreadCount = 120', 'MysqlPoolSize = 16',
                         'RedisRateLimitEnable = 1', 'RedisRateLimitMaxRequests = 100000000',
                         'MysqlPassword = retained-secret'):
                self.assertIn(line, config)

    def test_redis_comparison_changes_only_limit_switch_and_requires_complete_rounds(self):
        off=benchmark.configure('MysqlPassword = retained-secret\n',18080,'full',False)
        on=benchmark.configure('MysqlPassword = retained-secret\n',18080,'full',True)
        self.assertEqual(off.replace('RedisRateLimitEnable = 0','RedisRateLimitEnable = 1'),on)
        self.assertEqual(benchmark.REDIS_ORDER,(False,True,True,False,False,True))
        runs=[{'redis_rate_limit_enabled':flag,'successful':2000000,'failed':0,'not_attempted':0,
               'qps':80 if flag else 100,'latency_ms':{'p95':12 if flag else 10}} for flag in benchmark.REDIS_ORDER]
        result=benchmark.summarize_redis(runs)
        self.assertAlmostEqual(result['redis_on']['qps_change_vs_off_percent'],-20)
        self.assertAlmostEqual(result['redis_on']['p95_change_vs_off_percent'],20)
        with self.assertRaises(ValueError):benchmark.summarize_redis(runs[:-1])
        runs[0]['failed']=1
        with self.assertRaises(ValueError):benchmark.summarize_redis(runs)

    def test_optimization_comparison_keeps_both_redis_conditions_and_three_rounds(self):
        runs=[{'optimization':f'O{level}','redis_rate_limit_enabled':flag,'successful':2000000,
               'failed':0,'not_attempted':0,'qps':100+level*10,'latency_ms':{'p95':10-level}}
              for level,flag in benchmark.OPTIMIZATION_ORDER]
        result=benchmark.summarize_optimization(runs)
        self.assertAlmostEqual(result['O2_vs_O0']['redis_off']['qps_change_percent'],20)
        self.assertAlmostEqual(result['O2_vs_O0']['redis_on']['sampled_p95_change_percent'],-20)
        with self.assertRaises(ValueError):benchmark.summarize_optimization(runs[:-1])
        variants=[{**r,'optimization':'candidate' if r['optimization']=='O2' else 'baseline'} for r in runs]
        comparison=benchmark.summarize_optimization(variants,('baseline','candidate'))
        self.assertEqual(set(comparison['builds']),{'baseline','candidate'})
        self.assertAlmostEqual(comparison['candidate_vs_baseline']['redis_off']['qps_change_percent'],20)

    def test_tcp_port_selection_checks_all_local_addresses(self):
        with socket.socket() as occupied:
            occupied.bind(('127.0.3.1',0));port=occupied.getsockname()[1]
            # The old loopback-only availability check wrongly accepts this same port.
            with socket.socket() as narrow:narrow.bind(('127.0.0.1',port))
            with patch.object(benchmark,'TCP_PORTS',[port]):
                with self.assertRaisesRegex(ValueError,'no free isolated TCP'):
                    benchmark.free_tcp_port()

    def runs(self):
        return [{'mode': mode, 'qps': qps, 'latency_ms': {'p95': p95},
                 'successful': 2000000, 'failed': 0, 'not_attempted': 0}
                for mode, qps, p95 in [('off', 100, 10), ('snapshot', 98, 10.5), ('full', 96, 10.9)]
                for _ in range(3)]

    def test_targets_and_medians_are_measured_per_condition(self):
        runs = self.runs()
        groups = benchmark.summarize(runs)
        self.assertTrue(groups['full']['within_target'])
        self.assertAlmostEqual(groups['full']['qps_change_percent'], -4)
        self.assertAlmostEqual(groups['full']['p95_change_percent'], 9)
        for run in runs:
            if run['mode'] == 'full':
                run['qps'], run['latency_ms']['p95'] = 95, 11
        self.assertTrue(benchmark.summarize(runs)['full']['within_target'])
        for run in runs:
            if run['mode'] == 'full':
                run['qps'] = 94
        self.assertFalse(benchmark.summarize(runs)['full']['within_target'])

    def test_failures_and_short_runs_cannot_be_formal_acceptance(self):
        for field, value in [('successful', 20000), ('failed', 1), ('not_attempted', 1)]:
            runs = self.runs()
            runs[0][field] = value
            with self.assertRaises(ValueError):
                benchmark.summarize(runs)
        with self.assertRaises(ValueError):
            benchmark.summarize(self.runs()[:-1])

    def test_cleanup_failure_or_occupied_port_keeps_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'nginx.conf'
            config.write_text('private')
            process = Mock()
            with patch.object(benchmark, 'stop_process_group', side_effect=RuntimeError('still alive')):
                with self.assertRaises(RuntimeError):
                    benchmark.stop_owned(process, [12345], config)
            self.assertTrue(config.exists())
            with patch.object(benchmark, 'stop_process_group'), patch.object(benchmark, 'closed', return_value=False):
                with self.assertRaises(ValueError):
                    benchmark.stop_owned(process, [12345], config)
            self.assertTrue(config.exists())
            with patch.object(benchmark, 'stop_process_group'), patch.object(benchmark, 'closed', return_value=True):
                benchmark.stop_owned(process, [12345], config)
            self.assertFalse(config.exists())

    def test_collector_removes_database_config_without_changing_shared_environment(self):
        env = {'EPOLL_MONITOR_DB_NAME': 'private', 'EPOLL_MONITOR_DB_PASSWORD': 'secret',
               'EPOLL_MONITOR_TOKEN': 'token', 'PATH': 'path'}
        self.assertEqual(benchmark.monitor_environment(env, 'collector'),
                         {'EPOLL_MONITOR_TOKEN': 'token', 'PATH': 'path'})
        self.assertEqual(benchmark.monitor_environment(env, 'events'), env)
        self.assertEqual(env['EPOLL_MONITOR_DB_NAME'], 'private')

    def test_collector_must_prove_database_disabled_and_other_modes_running(self):
        workers = {'validity': 'complete', 'data': {'workers': [{'resources': {'cpu_percent': 0}}]}}
        disabled = (503, {'code': 'event_store_disabled'}, {})
        running = (200, {'data': {'detection': {'status': 'running', 'store_status': 'ok'}}}, {})
        for mode, reply in [('collector', disabled), ('events', running), ('full', running)]:
            with self.subTest(mode=mode), patch.object(benchmark, 'request', side_effect=[(200, workers, {}), reply]):
                self.assertIn('workers', benchmark.observe_monitor(12345, mode))
        with patch.object(benchmark, 'request', side_effect=[(200, workers, {}), running]):
            with self.assertRaisesRegex(ValueError, 'not disabled'):
                benchmark.observe_monitor(12345, 'collector')

    def test_no_polling_modes_only_sample_process_resources(self):
        for mode in ('snapshot', 'collector', 'events'):
            stopped = threading.Event()
            records, errors = [], []
            with self.subTest(mode=mode), patch.object(benchmark.os, 'sched_setaffinity'), \
                 patch.object(benchmark, 'sample_processes', return_value=([], {})), \
                 patch.object(benchmark, 'request') as request, \
                 patch.object(stopped, 'wait', side_effect=lambda _: stopped.set()):
                benchmark.poll_monitor(12345, Mock(pid=1), Mock(), range(4, 12), stopped,
                                       records, errors, {'phase': 'measured'}, mode)
                request.assert_not_called()
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0]['responses'], {})
                self.assertEqual(errors, [])

    def test_polling_profiles_use_the_recorded_endpoint_set(self):
        replies = {'snapshot': {'validity': 'complete'}, 'overview': {'validity': 'complete'},
                   'workers': {'validity': 'complete'},
                   'events': {'data': {'detection': {'status': 'running'}}}}
        for profile, expected in [('dashboard', ['snapshot']),
                                  ('dashboard-events', ['snapshot', 'events']),
                                  ('legacy', ['overview', 'workers', 'events'])]:
            stopped = threading.Event()
            records, errors = [], []
            with self.subTest(profile=profile), patch.object(benchmark.os, 'sched_setaffinity'), \
                 patch.object(benchmark, 'sample_processes', return_value=([], {})), \
                 patch.object(benchmark, 'request', side_effect=lambda _, endpoint: (200, replies[endpoint], {})) as request, \
                 patch.object(stopped, 'wait', side_effect=lambda _: stopped.set()):
                benchmark.poll_monitor(12345, Mock(pid=1), Mock(), range(4, 12), stopped,
                                       records, errors, {'phase': 'measured'}, profile=profile)
                self.assertEqual([call.args[1] for call in request.call_args_list], expected)
                self.assertEqual(list(records[0]['responses']), expected)
                self.assertEqual(errors, [])

    def test_resume_rejects_changed_conditions_and_inputs(self):
        args = Namespace(worker_threads=120, redis_pool_size=10, client_engine='threads',
                         http_poll_profile='legacy', balanced=True, balance_tolerance_percent=0, smoke=False)
        conditions = benchmark.run_conditions(args, 'config-hash')
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / 'binary'
            binary.write_bytes(b'frozen')
            previous = {**conditions, 'hashes': {str(binary): benchmark.sha(binary)}}
            for key in ('worker_threads', 'redis_pool_size', 'client_engine', 'http_poll_profile',
                        'measured_requests_per_round'):
                del previous[key]  # Historical manifests used the original defaults.
            benchmark.validate_resume_conditions(previous, conditions, [binary])
            for key, change in [('local_config_sha256', 'other'), ('worker_threads', 8),
                                ('redis_pool_size', 20), ('http_poll_profile', 'dashboard'),
                                ('allocation_bounds', benchmark.allocation_bounds(200, 4, 2))]:
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                    benchmark.validate_resume_conditions(previous, {**conditions, key: change}, [binary])
            binary.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'input changed'):
                benchmark.validate_resume_conditions(previous, conditions, [binary])

    def test_binary_resume_rejects_swapping_the_recorded_roles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline, candidate, monitor, report = [root / name for name in
                                                     ('nginx', 'nginx-o2', 'monitor', 'report.json')]
            for path in (baseline, candidate, monitor):
                path.write_text(path.name)
            benchmark.write(report, {'benchmark': {'result': {}}, 'context': {}})
            config = root / 'nginx.conf'
            config.write_text('worker_connections = 64\n')
            args = Namespace(worker_threads=120, redis_pool_size=10, client_engine='threads',
                             http_poll_profile='legacy', balanced=True, balance_tolerance_percent=0, smoke=False)
            run = {'directory': '01-O0-redis_off', 'optimization': 'O0', 'redis_rate_limit_enabled': False,
                   'successful': 2000000, 'failed': 0, 'not_attempted': 0}
            completed = root / run['directory']
            completed.mkdir()
            benchmark.write(completed / 'context.json', {'binary_sha256': benchmark.sha(baseline)})
            benchmark.write(completed / 'cleanup.json', {'confirmed': True})
            benchmark.write(root / 'runs.json', [run])
            argv = [str(benchmark.__file__), '--resume', str(root), '--output', str(root),
                    '--binary', str(candidate), '--o2-binary', str(baseline), '--monitor', str(monitor),
                    '--report', str(report), '--balanced', '--redis-limit-comparison']
            with patch.object(benchmark.os, 'sched_getaffinity', return_value=set(range(12))), \
                 patch.object(sys, 'argv', argv), patch.object(benchmark, 'closed', return_value=True), \
                 patch.object(benchmark, 'start_process_group', side_effect=AssertionError('started benchmark services')):
                benchmark.write(root / 'manifest.json', {
                    **benchmark.run_conditions(args, benchmark.sha(config)),
                    'scope': 'optimization_comparison_formal', 'optimization_order': benchmark.OPTIMIZATION_ORDER,
                    'hashes': {str(p): benchmark.sha(p) for p in (baseline, candidate, monitor, report)},
                })
                with self.assertRaisesRegex(ValueError, 'resume binary role changed'):
                    benchmark.main()

    def test_exploration_is_not_formal_acceptance(self):
        result = benchmark.exploration_summary(self.runs())
        self.assertIsNone(result['acceptance_verdict'])
        self.assertNotIn('within_target', result['groups']['full'])
        runs = self.runs()
        runs[0]['successful'] = 20000
        with self.assertRaises(ValueError):
            benchmark.exploration_summary(runs)


if __name__ == '__main__':
    unittest.main()
