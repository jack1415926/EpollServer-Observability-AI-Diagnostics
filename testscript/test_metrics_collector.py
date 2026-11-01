"""Compile the real C++ reader; isolate filesystem and /proc fixtures without a server."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
try:
    from .process_group import start_process_group, stop_process_group, remove_process_directory
except ImportError:
    from process_group import start_process_group, stop_process_group, remove_process_directory

ROOT = Path(__file__).resolve().parents[1]
BOOT = "11111111-2222-3333-4444-555555555555"


@unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux BOOTTIME and /proc")
class MetricsCollectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory(prefix="epoll-collector-build-")
        cls.addClassCleanup(cls.build.cleanup)
        cls.binary = Path(cls.build.name) / "probe"
        subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
                        "-I" + str(ROOT / "monitor/collector"),
                        "-I" + os.environ.get("JSON_INCLUDE", str(ROOT / ".deps/usr/include")),
                        str(ROOT / "monitor/collector/collector.cxx"),
                        str(ROOT / "monitor/collector/event_rules.cxx"),
                        str(ROOT / "testscript/collector_probe.cxx"), "-o", str(cls.binary)], check=True, timeout=90)

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="epoll-collector-test-"))
        self.processes = []
        self.addCleanup(remove_process_directory, self.root, self.processes)
        self.metrics = self.root / "metrics"
        self.metrics.mkdir(mode=0o700)
        self.proc = self.root / "proc"
        boot = self.proc / "sys/kernel/random/boot_id"
        boot.parent.mkdir(parents=True)
        boot.write_text(BOOT + "\n")
        self.process(100, 10, 1)
        self.process(101, 11, 100)
        self.process(102, 12, 100)
        self.master = {"schema_version": 1, "boot_id": BOOT, "master_pid": 100, "master_start_ticks": 10,
                       "sequence": 1, "write_failures_total": 0, "state": "running", "expected_workers": 2,
                       "workers": [{"worker_index": 0, "pid": 101, "process_start_ticks": 11},
                                   {"worker_index": 1, "pid": 102, "process_start_ticks": 12}]}
        self.manifest = self.metrics / f"master-{BOOT}-100-10.json"
        self.write(self.manifest, self.master)
        self.worker_files = []
        self.samples = []
        for index, pid, ticks in [(0, 101, 11), (1, 102, 12)]:
            snapshot = {"schema_version": 1, "boot_id": BOOT, "master_pid": 100, "master_start_ticks": 10,
                        "worker_index": index, "pid": pid, "process_start_ticks": ticks,
                        "sampled_at_unix_ms": int(time.time() * 1000),
                        "sampled_at_boottime_ms": self.now() - 50,
                        "sequence": 1, "collection_ok": True, "write_failures_total": 0,
                        "connections_current": index + 2, "receive_queue_messages": index + 4,
                        "send_queue_messages": index + 6}
            file = self.metrics / f"worker-{BOOT}-{pid}-{ticks}.json"
            self.write(file, snapshot)
            self.worker_files.append(file)
            self.samples.append(snapshot)

    @staticmethod
    def now():
        return int(time.clock_gettime(time.CLOCK_BOOTTIME) * 1000)

    def write(self, path, value):
        path.write_text(json.dumps(value))
        path.chmod(0o600)

    def process(self, pid, ticks, parent, state="S"):
        file = self.proc / str(pid) / "stat"
        file.parent.mkdir(exist_ok=True, parents=True)
        # A comm with spaces and ')' catches naive /proc stat tokenization.
        file.write_text(f"{pid} (name with ) spaces) {state} {parent} " + "0 " * 17 + str(ticks) + "\n")

    def collect(self, age=3000, manifest=None):
        result = subprocess.run([str(self.binary), str(manifest or self.manifest), str(age), str(self.proc)],
                                capture_output=True, text=True, timeout=5, check=True)
        return json.loads(result.stdout)

    def resource_process(self, cpu, rss=40, ticks=11, parent=100):
        fields = ['S', str(parent)] + ['0'] * 20
        fields[11], fields[12], fields[19], fields[21] = str(cpu), '0', str(ticks), str(rss)
        (self.proc / '101/stat').write_text('101 (name with ) spaces) ' + ' '.join(fields) + '\n')

    def resource_probe(self):
        probe = start_process_group([str(self.binary), str(self.manifest), '3000', str(self.proc), 'resources'],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.processes.append(probe)
        self.addCleanup(stop_process_group, probe, timeout=1)
        self.addCleanup(probe.stdin.close)
        self.addCleanup(probe.stdout.close)
        def take(whole=False):
            import select
            probe.stdin.write('sample\n'); probe.stdin.flush()
            self.assertTrue(select.select([probe.stdout], [], [], 5)[0], 'resource probe timed out')
            value = json.loads(probe.stdout.readline())
            return value if whole else value['workers'][0]
        return take

    def timing_sample(self, queue=None, processing=None, stamp=None, sequence=1, invalid=0):
        bounds=[1,5,10,25,50,100,250,500,1000,2500,5000,10000,50000,100000,1000000,None]
        hist={'bucket_upper_bounds_us':bounds,'queue_wait':{'buckets':queue or [0]*16,'invalid_total':invalid},
              'processing':{'buckets':processing or [0]*16,'invalid_total':invalid}}
        sample={**self.samples[0],'sampled_at_boottime_ms':self.now()-50 if stamp is None else stamp,
                'sequence':sequence,'request_timings':hist}
        self.write(self.worker_files[0],sample)
        return sample

    def test_timing_window_quantiles_repeated_and_empty_windows(self):
        take=self.resource_probe();stamp=self.now()-2200
        self.timing_sample(stamp=stamp)
        first=take()['timings'];self.assertEqual(first['reason'],'warming_up')
        queue=[0]*16;queue[8]=95;queue[14]=5
        processing=[0]*16;processing[2]=100
        self.timing_sample(queue,processing,stamp+1000,2)
        second=take()['timings']
        self.assertEqual(second['queue_wait']['window_samples'],100)
        self.assertEqual(second['queue_wait']['p95_upper_bound_us'],1000)
        self.assertEqual(second['processing']['p50_upper_bound_us'],10)
        self.assertEqual(take()['timings'],second)
        self.timing_sample(queue,processing,stamp+1500,3)
        empty=take()['timings']['processing']
        self.assertEqual(empty['window_samples'],0)
        self.assertEqual(empty['reason'],'no_samples');self.assertIsNone(empty['p95_upper_bound_us'])

    def test_redis_timing_optional_independent_baseline_and_validation(self):
        take=self.resource_probe();stamp=self.now()-2400
        def publish(offset, seq, redis):
            sample=self.timing_sample(stamp=stamp+offset,sequence=seq)
            if redis is not None: sample['request_timings']['redis_rate_limit']=redis
            self.write(self.worker_files[0],sample)
            return take()['timings']
        hist={'enabled':True,'buckets':[0]*16,'invalid_total':0}
        legacy=publish(0,1,None)
        self.assertEqual(legacy['redis_rate_limit']['reason'],'unsupported')
        self.assertEqual(publish(100,2,hist)['redis_rate_limit']['reason'],'warming_up')
        hist['buckets'][11]=10
        second=publish(300,3,hist)
        self.assertEqual(second['redis_rate_limit']['window_samples'],10)
        self.assertEqual(second['redis_rate_limit']['p95_upper_bound_us'],10000)
        self.assertEqual(take()['timings'],second)
        hist['buckets'][11]=0
        reset=publish(500,4,hist)
        self.assertEqual(reset['redis_rate_limit']['reason'],'baseline_reset')
        self.assertEqual(reset['processing']['reason'],'no_samples')
        for seq,redis,reason in [(5,{'enabled':False},'disabled'),(6,None,'unsupported'),
                (7,{'enabled':1},'invalid_timings'),
                (8,{'enabled':True,'buckets':[True]*16,'invalid_total':0},'invalid_timings'),
                (9,{'enabled':True,'buckets':[2**64-1,1]+[0]*14,'invalid_total':0},'invalid_timings')]:
            value=publish(500+seq*100,seq,redis)
            self.assertEqual(value['status'],'available')
            self.assertEqual(value['redis_rate_limit']['reason'],reason)
            self.assertIsNone(value['redis_rate_limit']['p95_upper_bound_us'])
            self.assertIsNone(value['redis_rate_limit']['sample_count_total'])
        self.assertEqual(publish(1600,10,hist)['redis_rate_limit']['reason'],'warming_up')
        hist['invalid_total']=1
        empty=publish(1800,11,hist)['redis_rate_limit']
        self.assertEqual(empty['reason'],'clock_unavailable')
        self.assertEqual(empty['window_samples'],0)
        self.assertEqual(empty['window_invalid'],1)
        publish(2000,12,{'enabled':False})
        self.assertEqual(publish(2200,13,hist)['redis_rate_limit']['reason'],'warming_up')
        stale=self.timing_sample(stamp=self.now()-10000,sequence=14)
        stale['request_timings']['redis_rate_limit']=hist;self.write(self.worker_files[0],stale)
        self.assertIsNone(take()['timings']['redis_rate_limit']['sample_count_total'])
        restored=self.timing_sample(stamp=self.now()-5,sequence=15)
        restored['request_timings']['redis_rate_limit']=hist;self.write(self.worker_files[0],restored)
        self.assertEqual(take()['timings']['redis_rate_limit']['reason'],'warming_up')

    def test_timing_overflow_invalid_clock_and_histogram_validation(self):
        self.assertEqual(self.collect()['workers'][0]['timings']['reason'],'unsupported')
        take=self.resource_probe();stamp=self.now()-2200;self.timing_sample(stamp=stamp);take()
        buckets=[0]*16;buckets[-1]=10
        sample=self.timing_sample(buckets,buckets,stamp+1000,2,invalid=1)
        value=take()['timings']['queue_wait']
        self.assertTrue(value['p95_overflow']);self.assertIsNone(value['p95_upper_bound_us'])
        self.assertEqual(value['overflow_samples'],10);self.assertEqual(value['window_invalid'],1)
        self.timing_sample(buckets,buckets,stamp+1500,3,invalid=2)
        value=take()['timings']['queue_wait'];self.assertEqual(value['reason'],'clock_unavailable')
        bad=[]
        bad.append({**sample,'request_timings':None})
        import copy
        for key,position,new in [('buckets',0,True),('buckets',1,-1),('buckets',2,1.5)]:
            broken=copy.deepcopy(sample);broken['request_timings']['queue_wait'][key][position]=new;bad.append(broken)
        broken=copy.deepcopy(sample);broken['request_timings']['queue_wait']['buckets']=[2**64-1,1]+[0]*14;bad.append(broken)
        broken=copy.deepcopy(sample);broken['request_timings']['bucket_upper_bounds_us'][0]=1.0;bad.append(broken)
        broken=copy.deepcopy(sample);broken['request_timings']['processing']['buckets']=[0]*15;bad.append(broken)
        for value in bad:
            self.write(self.worker_files[0],value)
            row=self.collect()['workers'][0]
            self.assertEqual(row['status'],'fresh');self.assertEqual(row['timings']['reason'],'invalid_timings')
            self.assertIsNone(row['timings']['queue_wait']['sample_count_total'])

    def test_timing_baselines_reset_on_rollback_stale_and_failed_manifest(self):
        take=self.resource_probe();stamp=self.now()-2100
        self.timing_sample([10]+[0]*15,stamp=stamp);take()
        self.timing_sample([9]+[0]*15,stamp=stamp+500,sequence=2)
        self.assertEqual(take()['timings']['reason'],'baseline_reset')
        self.timing_sample(stamp=self.now()-10000,sequence=3)
        stale=take()['timings'];self.assertEqual(stale['reason'],'stale')
        self.assertIsNone(stale['queue_wait']['sample_count_total'])
        self.timing_sample(stamp=self.now()-20,sequence=4)
        self.assertEqual(take()['timings']['reason'],'warming_up')
        original=self.manifest.read_text();self.manifest.unlink();take(whole=True)
        self.manifest.write_text(original);self.manifest.chmod(0o600)
        self.assertEqual(take()['timings']['reason'],'warming_up')

    def test_timing_worker_reuse_and_membership_gap_reset(self):
        take=self.resource_probe();sample=self.timing_sample();take()
        self.process(101,99,100)
        self.master['workers'][0]['process_start_ticks']=99;self.write(self.manifest,self.master)
        self.worker_files[0].unlink()
        file=self.metrics/f'worker-{BOOT}-101-99.json'
        self.write(file,{**sample,'process_start_ticks':99})
        self.assertEqual(take()['timings']['reason'],'warming_up')
        member=self.master['workers'].pop(0);self.write(self.manifest,self.master);take(whole=True)
        self.master['workers'].insert(0,member);self.write(self.manifest,self.master)
        self.assertEqual(take()['timings']['reason'],'warming_up')

    def test_request_counters_legacy_invalid_and_unsigned_range(self):
        self.assertEqual(self.collect()['workers'][0]['requests']['reason'], 'unsupported')
        counts = {'received_total':2**40,'completed_total':2**40-1,'protocol_errors_total':3}
        sample = {**self.samples[0], 'request_counters':counts}
        self.write(self.worker_files[0], sample)
        value = self.collect()['workers'][0]['requests']
        self.assertEqual(value['received_total'],2**40)
        self.assertIsNone(value['completed_per_second'])
        for invalid in (None, {}, {**counts,'received_total':True}, {**counts,'completed_total':-1},
                        {**counts,'protocol_errors_total':1.5}, {**counts,'received_total':2**64}):
            with self.subTest(invalid=invalid):
                self.write(self.worker_files[0], {**sample,'request_counters':invalid})
                row = self.collect()['workers'][0]
                self.assertEqual(row['status'],'fresh')
                self.assertEqual(row['requests']['reason'],'invalid_counters')
                self.assertIsNone(row['requests']['received_total'])

    def test_request_rates_repeated_sample_rollback_and_stale_reset(self):
        take = self.resource_probe()
        stamp = self.now()-2200
        def publish(completed, sampled, sequence, **extra):
            value = {**self.samples[0], 'sampled_at_boottime_ms':sampled, 'sequence':sequence,
                     'request_counters':{'received_total':completed+1,'completed_total':completed,'protocol_errors_total':2}, **extra}
            self.write(self.worker_files[0],value)
        publish(10,stamp,1)
        self.assertEqual(take()['requests']['reason'],'warming_up')
        publish(30,stamp+1000,2)
        second = take()['requests']
        self.assertEqual(second['completed_per_second'],20)
        self.assertEqual(second['completed_delta'],20)
        self.assertEqual(take()['requests'],second)
        publish(31,stamp+1000,2)
        self.assertEqual(take()['requests']['reason'],'baseline_reset')
        self.assertIsNone(take()['requests']['completed_per_second'])
        publish(5,stamp+1500,3)
        self.assertEqual(take()['requests']['reason'],'baseline_reset')
        publish(8,self.now()-10000,4)
        stale = take()
        self.assertEqual(stale['requests']['reason'],'stale')
        self.assertIsNone(stale['requests']['completed_total'])
        publish(50,self.now()-100,5)
        self.assertEqual(take()['requests']['reason'],'warming_up')

    def test_request_rates_reset_on_manifest_and_worker_identity_change(self):
        take = self.resource_probe()
        sample = {**self.samples[0], 'request_counters':{'received_total':10,'completed_total':10,'protocol_errors_total':0}}
        self.write(self.worker_files[0],sample); take()
        original = self.manifest.read_text()
        self.manifest.unlink(); take(whole=True)
        self.manifest.write_text(original); self.manifest.chmod(0o600)
        self.write(self.worker_files[0], {**sample,'sampled_at_boottime_ms':self.now()-10,'sequence':2})
        self.assertEqual(take()['requests']['reason'],'warming_up')
        self.process(101,99,100)
        self.master['workers'][0]['process_start_ticks'] = 99
        self.write(self.manifest,self.master)
        self.worker_files[0].unlink()
        file = self.metrics/f'worker-{BOOT}-101-99.json'
        self.write(file,{**sample,'process_start_ticks':99,'sequence':1,'sampled_at_boottime_ms':self.now()-5})
        self.assertEqual(take()['requests']['reason'],'warming_up')

    def test_resource_rates_rss_and_stale_business_are_independent(self):
        self.resource_process(100)
        take = self.resource_probe()
        first = take()['resources']
        self.assertIsNone(first['cpu_percent'])
        self.assertEqual(first['reason'], 'cpu_warming_up')
        self.assertEqual(first['rss_bytes'], 40 * os.sysconf('SC_PAGE_SIZE'))
        self.write(self.worker_files[0], {**self.samples[0], 'sampled_at_boottime_ms': self.now()-10000})
        time.sleep(.05)
        self.resource_process(120)
        row = take(); value = row['resources']
        self.assertEqual(row['status'], 'stale')
        self.assertIsNone(row['metrics']['connections_current'])
        self.assertEqual(value['status'], 'available')
        self.assertAlmostEqual(value['cpu_percent'], 20*100000/os.sysconf('SC_CLK_TCK')/value['interval_ms'])
        self.assertGreater(value['cpu_percent'], 100, 'multi-core percentages are not clamped')

    def test_resource_reset_failures_and_identity_reuse(self):
        self.resource_process(100)
        take = self.resource_probe(); take()
        time.sleep(.02); self.resource_process(99)
        self.assertEqual(take()['resources']['reason'], 'cpu_counter_reset')
        self.resource_process(110, rss='bad')
        time.sleep(.02)
        value = take()['resources']
        self.assertIsNotNone(value['cpu_percent']); self.assertIsNone(value['rss_bytes'])
        self.assertEqual(value['reason'], 'rss_unavailable')
        self.resource_process('bad', rss=50)
        value = take()['resources']
        self.assertIsNone(value['cpu_percent']); self.assertEqual(value['rss_bytes'], 50*os.sysconf('SC_PAGE_SIZE'))
        self.resource_process(120)
        self.assertEqual(take()['resources']['reason'], 'cpu_warming_up')
        self.resource_process(130, ticks=999)
        row = take()
        self.assertEqual(row['resources']['reason'], 'identity_mismatch')
        self.assertIsNone(row['resources']['rss_bytes'])
        self.resource_process(140)
        self.assertEqual(take()['resources']['reason'], 'cpu_warming_up')
        (self.proc/'101/stat').unlink()
        self.assertEqual(take()['resources']['reason'], 'dead')
        self.resource_process(150)
        self.assertEqual(take()['resources']['reason'], 'cpu_warming_up')

    def test_resource_baseline_does_not_cross_master_restart_or_failed_manifest(self):
        self.resource_process(100)
        take = self.resource_probe(); take()
        self.process(100, 99, 1)
        self.write(self.manifest, {**self.master, 'master_start_ticks':99})
        # Invalid instance clears all baselines before a formerly valid identity returns.
        take(whole=True)
        self.process(100, 10, 1); self.write(self.manifest, self.master)
        self.assertEqual(take()['resources']['reason'], 'cpu_warming_up')
        self.write(self.manifest, {**self.master, 'workers':[]})
        self.assertEqual(take(whole=True)['workers'], [])
        self.write(self.manifest, self.master)
        self.assertEqual(take()['resources']['reason'], 'cpu_warming_up')

    def assert_partial(self, result, status):
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["valid_workers"], 1)
        self.assertEqual(result["workers"][0]["status"], status)
        self.assertEqual(result["partial_sums"]["connections_current"], 3)
        self.assertIsNone(result["totals"]["connections_current"])
        self.assertIsNone(result["workers"][0]["metrics"]["connections_current"])

    def test_complete_and_only_declared_workers_are_summed(self):
        # Orphan/stale files are neither discovered nor admitted by directory scanning.
        (self.metrics / "worker-orphan.json").write_text("invalid")
        (self.metrics / "master-orphan.json").write_text("invalid")
        result = self.collect()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["valid_workers"], 2)
        self.assertEqual(result["totals"], {"connections_current": 5, "receive_queue_messages": 9, "send_queue_messages": 13})
        self.assertEqual(result["partial_sums"], result["totals"])
        self.assertEqual(result["tcp_health"], "not_probed")

    def test_missing_corrupt_unsupported_and_typed_worker_fields(self):
        file = self.worker_files[0]
        for value, status in [(None, "missing"), ("{", "invalid_json"),
                              ({**self.samples[0], "schema_version": 2}, "unsupported_schema"),
                              ({**self.samples[0], "connections_current": -1}, "invalid_fields"),
                              ({**self.samples[0], "connections_current": True}, "invalid_fields"),
                              ({**self.samples[0], "connections_current": 1.0}, "invalid_fields"),
                              ({**self.samples[0], "collection_ok": "true"}, "invalid_fields")]:
            with self.subTest(value=value):
                if value is None:
                    file.unlink()
                elif isinstance(value, str):
                    file.write_text(value)
                    file.chmod(0o600)
                else:
                    self.write(file, value)
                self.assert_partial(self.collect(), status)

    def test_worker_identity_mismatch_and_parent_pid_reuse(self):
        for key, value in [("boot_id", "old"), ("master_pid", 99), ("master_start_ticks", 9),
                           ("pid", 999), ("process_start_ticks", 999), ("worker_index", 1)]:
            with self.subTest(key=key):
                self.write(self.worker_files[0], {**self.samples[0], key: value})
                self.assert_partial(self.collect(), "snapshot_identity_mismatch")
        self.write(self.worker_files[0], self.samples[0])
        self.process(101, 999, 100)
        self.assert_partial(self.collect(), "identity_mismatch")
        self.process(101, 11, 999)
        self.assert_partial(self.collect(), "identity_mismatch")

    def test_event_rules_distinguish_snapshot_and_process_identity(self):
        def events():
            output = subprocess.check_output([str(self.binary), str(self.manifest), "3000",
                                              str(self.proc), "events"], text=True, timeout=5)
            return {event["rule"] for event in json.loads(output)}
        self.write(self.worker_files[0], {**self.samples[0], "master_start_ticks": 999})
        self.assertEqual(events(), {"collection_unavailable"})
        self.write(self.worker_files[0], self.samples[0])
        self.process(101, 999, 100)
        self.assertEqual(events(), {"collection_unavailable", "worker_process_anomaly"})

    def test_expired_future_and_collection_failed(self):
        for changes, status in [({"sampled_at_boottime_ms": self.now() - 10000}, "stale"),
                                ({"sampled_at_boottime_ms": self.now() + 10000}, "future_sample"),
                                ({"collection_ok": False}, "collection_failed")]:
            with self.subTest(status=status):
                self.write(self.worker_files[0], {**self.samples[0], **changes})
                self.assert_partial(self.collect(), status)
        # Wall clock age is deliberately irrelevant to same-boot freshness.
        self.write(self.worker_files[0], {**self.samples[0], "sampled_at_unix_ms": 0})
        self.assertEqual(self.collect()["status"], "complete")

    def test_dead_zombie_and_unreadable_process(self):
        self.process(101, 11, 100, "Z")
        self.assert_partial(self.collect(), "dead")
        (self.proc / "101/stat").unlink()
        self.assert_partial(self.collect(), "dead")
        (self.proc / "101/stat").write_text("broken")
        self.assert_partial(self.collect(), "process_unavailable")

    def test_no_valid_workers_never_returns_fabricated_zero(self):
        for file in self.worker_files:
            file.unlink()
        result = self.collect()
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["valid_workers"], 0)
        self.assertIsNone(result["partial_sums"]["connections_current"])
        self.assertIsNone(result["totals"]["connections_current"])

    def test_master_missing_malformed_and_invalid_identities(self):
        for changes, reason in [({"schema_version": 99}, "unsupported_schema"),
                                ({"boot_id": "old"}, "master_identity_mismatch"),
                                ({"expected_workers": False}, "invalid_fields"),
                                ({"workers": [self.master["workers"][0]] * 2}, "duplicate_worker_identity")]:
            with self.subTest(changes=changes):
                self.write(self.manifest, {**self.master, **changes})
                result = self.collect()
                self.assertEqual(result["status"], "unavailable")
                self.assertEqual(result["reason"], reason)
        self.manifest.unlink()
        self.assertEqual(self.collect()["reason"], "missing")

    def test_master_pid_reuse_exit_and_name_mismatch(self):
        self.process(100, 999, 1)
        self.assertEqual(self.collect()["reason"], "identity_mismatch")
        self.process(100, 10, 1, "Z")
        self.assertEqual(self.collect()["reason"], "dead")
        self.process(100, 10, 1)
        wrong_name = self.manifest.with_name("master-wrong.json")
        self.write(wrong_name, self.master)
        self.assertEqual(self.collect(manifest=wrong_name)["reason"], "master_identity_mismatch")

    def test_expected_count_is_not_roster_length_and_stopping_is_not_complete(self):
        self.write(self.manifest, {**self.master, "workers": self.master["workers"][:1]})
        self.assertEqual(self.collect()["status"], "partial")
        self.write(self.manifest, {**self.master, "state": "stopping"})
        result = self.collect()
        self.assertEqual(result["status"], "stopping")
        self.assertIsNone(result["totals"]["connections_current"])

    def test_unsafe_directory_symlink_fifo_oversize_and_duplicate_json_keys(self):
        file = self.worker_files[0]
        original = file.read_text()
        file.unlink()
        file.symlink_to(self.worker_files[1])
        self.assert_partial(self.collect(), "unreadable")
        file.unlink()
        os.mkfifo(file, 0o600)
        self.assert_partial(self.collect(), "invalid_file")
        file.unlink()
        file.write_text("x" * 16385)
        file.chmod(0o600)
        self.assert_partial(self.collect(), "invalid_file")
        file.write_text(original[:-1] + ', "pid": 101}')
        self.assert_partial(self.collect(), "invalid_json")
        self.metrics.chmod(0o777)
        self.assertEqual(self.collect()["reason"], "directory_unavailable")
        self.metrics.chmod(0o700)

    def collect_during_change(self, pid, change, age=3000):
        # A synthetic /proc FIFO pauses the actual reader at the first Worker check.
        # Restore a regular stat file before resuming so later identity reads proceed.
        file = self.proc / str(pid) / "stat"
        text = file.read_bytes()
        file.unlink()
        os.mkfifo(file, 0o600)
        errors = []
        def writer():
            try:
                with file.open("wb", buffering=0) as stream:
                    file.unlink()
                    self.process(pid, pid - 90, 100)
                    change()
                    stream.write(text)
            except Exception as error:
                errors.append(error)
        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        result = self.collect(age=age)
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        return result

    def test_directory_symlink_suffixes_are_rejected(self):
        link = self.root / "link"
        link.symlink_to(self.metrics, target_is_directory=True)
        for suffix in ("", "/", "/.", "/./"):
            manifest = str(link) + suffix + "/" + self.manifest.name
            with self.subTest(suffix=suffix):
                self.assertEqual(self.collect(manifest=manifest)["reason"], "directory_unavailable")

    def test_expiry_during_final_identity_check_discards_sums(self):
        # Pause the second Worker, replace the first stat with a FIFO, then delay
        # only its final identity check. No production /proc file is modified.
        first = self.proc / "101/stat"
        text = first.read_bytes()
        errors = []
        threads = []
        def final_check():
            try:
                with first.open("wb", buffering=0) as stream:
                    time.sleep(0.25)
                    first.unlink()
                    first.write_bytes(text)
                    stream.write(text)
            except Exception as error:
                errors.append(error)
        def install_fifo():
            # Refresh samples after the compiler/test runner's scheduling delays.
            for file, sample in zip(self.worker_files, self.samples):
                self.write(file, {**sample, "sampled_at_boottime_ms": self.now()})
            first.unlink()
            os.mkfifo(first, 0o600)
            thread = threading.Thread(target=final_check, daemon=True)
            thread.start()
            threads.append(thread)
        result = self.collect_during_change(102, install_fifo, age=200)
        for thread in threads:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result["status"], "instance_changed")
        self.assertEqual(result["valid_workers"], 0)
        self.assertIsNone(result["totals"]["connections_current"])

    def test_membership_change_during_read_discards_all_sums(self):
        result = self.collect_during_change(101, lambda: self.write(
            self.manifest, {**self.master, "sequence": 2, "state": "stopping"}))
        self.assertEqual(result["status"], "instance_changed")
        self.assertEqual(result["workers"], [])
        self.assertEqual(result["valid_workers"], 0)
        self.assertIsNone(result["partial_sums"]["connections_current"])

    def test_previously_read_worker_exits_during_collection(self):
        result = self.collect_during_change(102, lambda: self.process(101, 11, 100, "Z"))
        self.assertEqual(result["status"], "instance_changed")
        self.assertEqual(result["workers"], [])
        self.assertIsNone(result["totals"]["connections_current"])


if __name__ == "__main__":
    unittest.main()
