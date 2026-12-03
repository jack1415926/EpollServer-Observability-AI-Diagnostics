#!/usr/bin/env python3
"""Offline summaries of completed Redis comparisons; no services or new load."""
import argparse
from datetime import datetime
import json
from pathlib import Path

from performance_sampler import process_summary, system_summary
from protocol import require

STAGES = ('queue_wait', 'processing', 'redis_rate_limit')


def quantile(buckets, bounds, percentile):
    count = sum(buckets)
    if not count: return None
    rank = (count * percentile + 99) // 100
    total = 0
    for n, bound in zip(buckets, bounds):
        total += n
        if total >= rank: return bound
    raise ValueError('invalid histogram')


def timing_windows(samples, allocation):
    start = allocation['measurement_started_boottime_sec'] * 1000
    finish = allocation['measurement_finished_boottime_sec'] * 1000
    result = {stage: {'buckets': [0]*16, 'samples': 0, 'invalid': 0, 'worker_windows': 0} for stage in STAGES}
    seen = set(); bounds = None
    for sample in samples:
        response = sample['responses'].get('snapshot') or sample['responses'].get('workers')
        if not response: continue
        data = response['data']; master = data['master']
        for worker in data['workers']:
            if worker['status'] != 'fresh': continue
            timings = worker['timings']
            for stage in STAGES:
                value = timings[stage]; delta = value['window_buckets']; interval = value['interval_ms']
                if delta is None or interval is None: continue
                end = worker['sampled_at_boottime_ms']
                if end - interval < start or end > finish: continue
                require(str(worker['pid']) in allocation['workers'], 'unexpected timing Worker')
                key = (master['boot_id'], master['master_pid'], master['master_start_ticks'],
                       worker['pid'], worker['process_start_ticks'], worker['sequence'], stage)
                if key in seen: continue
                seen.add(key)
                current = timings['bucket_upper_bounds_us']
                require(bounds is None or bounds == current, 'timing bucket boundaries changed')
                bounds = current
                require(len(delta) == 16 and sum(delta) == value['window_samples'], 'invalid timing window')
                item = result[stage]
                item['buckets'] = [a+b for a,b in zip(item['buckets'], delta)]
                item['samples'] += sum(delta); item['invalid'] += value['window_invalid']; item['worker_windows'] += 1
    for item in result.values():
        item['p50_upper_bound_us'] = quantile(item['buckets'], bounds, 50) if bounds else None
        item['p95_upper_bound_us'] = quantile(item['buckets'], bounds, 95) if bounds else None
    return result


def summarize(root):
    summary = json.loads((root/'summary.json').read_text())
    require(summary['scope'] in ('redis_comparison_formal','optimization_comparison_formal','implementation_comparison_formal','thread_comparison_formal','thread_screen','pool_comparison_formal','pool_screen') and summary['cleanup_confirmed'], 'completed formal comparison required')
    rounds = []
    for run in summary['runs']:
        directory = root/run['directory']
        raw = json.loads((directory/'measured.json').read_text()); allocation = raw['allocation']
        http = json.loads((directory/'http-samples.json').read_text())
        require(not http['errors'], 'HTTP polling failed')
        timings = timing_windows(http['samples'], allocation)
        for stage in STAGES[:2] + (('redis_rate_limit',) if run['redis_rate_limit_enabled'] else ()):
            require(timings[stage]['samples'] > 0 and timings[stage]['invalid'] == 0, 'missing/invalid timing evidence')
        resources = json.loads((directory/'measured-resources.json').read_text())
        epoch = datetime.fromisoformat(resources['started_utc']).timestamp()*1000
        begin = (allocation['measurement_started_unix_ms'] - epoch)/1000
        end = (allocation['measurement_finished_unix_ms'] - epoch)/1000
        selected = [s for previous,s in zip(resources['samples'], resources['samples'][1:])
                    if previous['elapsed_sec'] >= begin and s['elapsed_sec'] <= end]
        require(selected, 'no complete measurement resource intervals')
        rounds.append({**run, 'timing_observed_windows': timings,
                       'resource_intervals': len(selected), 'processes': process_summary(selected),
                       'system': system_summary(selected),
                       'client_start_skew_ms': allocation['client_start_skew_ms'],
                       'worker_connections': allocation['preparation_verified_counts']})
    return {'groups': summary['groups'], 'rounds': rounds,
            'timing_scope': 'Unique per-Worker histogram windows wholly within measurement; HTTP polling every 2 seconds does not cover every request.',
            'resource_scope': 'Only complete 0.5-second intervals within the client measurement window; UTC alignment for resource samples.',
            'percentile_scope': 'Nearest-rank upper bounds over pooled observed window buckets per round; not sums or differences of stage percentiles.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    result = summarize(args.directory)
    (args.directory/'analysis.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result['groups'],indent=2))


if __name__ == '__main__': main()
