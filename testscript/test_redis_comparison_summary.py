import copy
import unittest
from summarize_redis_comparison import timing_windows, quantile


class RedisSummaryTests(unittest.TestCase):
    def test_quantiles_preserve_empty_and_overflow_and_use_bucket_counts(self):
        self.assertIsNone(quantile([0,0],[10,None],95))
        self.assertEqual(quantile([95,5],[10,None],95),10)
        self.assertIsNone(quantile([94,6],[10,None],95))

    def test_timing_windows_exclude_boundaries_deduplicate_and_keep_null_stage(self):
        histogram={'window_buckets':[3]+[0]*15,'interval_ms':1000,'window_samples':3,'window_invalid':0}
        empty={'window_buckets':None,'interval_ms':None}
        data={'master':{'boot_id':'boot','master_pid':1,'master_start_ticks':2},'workers':[
            {'status':'fresh','pid':3,'process_start_ticks':4,'sequence':5,'sampled_at_boottime_ms':3000,
             'timings':{'queue_wait':histogram,'processing':histogram,'redis_rate_limit':empty,
                       'bucket_upper_bounds_us':[1]*15+[None]}}]}
        sample={'responses':{'workers':{'data':data}}}
        allocation={'measurement_started_boottime_sec':2,'measurement_finished_boottime_sec':4,'workers':{'3':{}}}
        before=copy.deepcopy(sample);before['responses']['workers']['data']['workers'][0]['sampled_at_boottime_ms']=2500
        after=copy.deepcopy(sample);after['responses']['workers']['data']['workers'][0]['sampled_at_boottime_ms']=4500
        snapshot={'responses':{'snapshot':{'data':data}}}
        result=timing_windows([before,snapshot,sample,after],allocation)
        self.assertEqual(result['processing']['samples'],3)
        self.assertEqual(result['processing']['worker_windows'],1)
        self.assertEqual(result['processing']['p95_upper_bound_us'],1)
        self.assertEqual(result['redis_rate_limit']['samples'],0)
        self.assertIsNone(result['redis_rate_limit']['p95_upper_bound_us'])
