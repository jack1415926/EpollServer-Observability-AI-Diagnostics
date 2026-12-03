#!/usr/bin/env python3
"""Matched monitoring overhead and explicit decomposition; private Redis and monitoring MySQL."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time

from benchmark_worker_snapshot import configuration
from balanced_load import allocation_bounds
from import_experiment import upload
from performance_sampler import process_summary, sample_processes
from process_group import run_process_group, start_process_group, stop_process_group
from protocol import require
from test_http_monitor import TOKEN, free_port, identity, request, wait_for
from test_shutdown import children
from test_stage3_live import TestDatabase

ROOT = Path(__file__).resolve().parents[1]
ORDER = ('off', 'snapshot', 'full', 'full', 'off', 'snapshot', 'snapshot', 'full', 'off')
EXPLORATION_MODES = ('off', 'snapshot', 'collector', 'events', 'full')
TCP_PORTS = range(18080, 18180)
REDIS_ORDER = (False, True, True, False, False, True)
OPTIMIZATION_ORDER = ((0,False),(2,False),(0,True),(2,True),
                      (2,True),(0,True),(2,False),(0,False),
                      (0,False),(2,False),(0,True),(2,True))
HTTP_POLL_PROFILES = {
    'dashboard': ('snapshot',),
    'dashboard-events': ('snapshot', 'events'),
    'legacy': ('overview', 'workers', 'events'),
}


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def configure(source, port, mode, redis_enabled=True, worker_threads=120, redis_pool_size=10):
    require(worker_threads > 0, 'worker threads must be positive')
    require(redis_pool_size > 0, 'Redis pool size must be positive')
    overrides = {'WorkerProcesses': 4, 'ProcMsgRecvWorkThreadCount': worker_threads,
                 'MysqlPoolSize': 16, 'worker_connections': 10000, 'RedisRateLimitEnable': int(redis_enabled),
                 'RedisPoolSize': redis_pool_size}
    lines = []
    for line in configuration(source, port, mode != 'off').splitlines():
        match = re.match(r'\s*([A-Za-z0-9_]+)\s*=', line)
        if not match or match[1] not in overrides:
            lines.append(line)
    return '\n'.join(lines + [f'{k} = {v}' for k, v in overrides.items()]) + '\n'


def summarize(runs):
    groups = {}
    for mode in ('off', 'snapshot', 'full'):
        group = [r for r in runs if r['mode'] == mode]
        require(len(group) == 3, 'each condition requires three measured rounds')
        require(all(r['failed'] == r['not_attempted'] == 0 and r['successful'] == 2000000
                    and r['qps'] > 0 and r['latency_ms']['p95'] > 0 for r in group),
                'formal workload incomplete or failed')
        groups[mode] = {'median_qps': statistics.median(r['qps'] for r in group),
                        'median_sampled_p95_ms': statistics.median(r['latency_ms']['p95'] for r in group),
                        'qps_range': [min(r['qps'] for r in group), max(r['qps'] for r in group)],
                        'sampled_p95_range_ms': [min(r['latency_ms']['p95'] for r in group),
                                                 max(r['latency_ms']['p95'] for r in group)]}
    for mode in ('snapshot', 'full'):
        groups[mode]['qps_change_percent'] = (groups[mode]['median_qps'] / groups['off']['median_qps'] - 1) * 100
        groups[mode]['p95_change_percent'] = (groups[mode]['median_sampled_p95_ms'] / groups['off']['median_sampled_p95_ms'] - 1) * 100
        groups[mode]['within_target'] = (groups[mode]['median_qps'] >= groups['off']['median_qps'] * 0.95 and
                                         groups[mode]['median_sampled_p95_ms'] <= groups['off']['median_sampled_p95_ms'] * 1.10)
    return groups


def summarize_redis(runs, expected_rounds=3, expected_requests=2000000):
    groups = {}
    for enabled in (False, True):
        group = [r for r in runs if r['redis_rate_limit_enabled'] == enabled]
        require(len(group) == expected_rounds, 'Redis comparison round count mismatch')
        require(all(r['successful'] == expected_requests and r['failed'] == r['not_attempted'] == 0
                    and r['qps'] > 0 and r['latency_ms']['p95'] > 0 for r in group), 'incomplete Redis comparison')
        groups['redis_on' if enabled else 'redis_off'] = {
            'median_qps': statistics.median(r['qps'] for r in group),
            'qps_range': [min(r['qps'] for r in group), max(r['qps'] for r in group)],
            'median_sampled_p95_ms': statistics.median(r['latency_ms']['p95'] for r in group),
            'sampled_p95_range_ms': [min(r['latency_ms']['p95'] for r in group), max(r['latency_ms']['p95'] for r in group)]}
    off, on = groups['redis_off'], groups['redis_on']
    groups['redis_on']['qps_change_vs_off_percent'] = (on['median_qps'] / off['median_qps'] - 1) * 100
    groups['redis_on']['p95_change_vs_off_percent'] = (on['median_sampled_p95_ms'] / off['median_sampled_p95_ms'] - 1) * 100
    return groups


def summarize_optimization(runs, labels=('O0','O2'), expected_rounds=3, expected_requests=2000000):
    groups = {name: summarize_redis([r for r in runs if r['optimization'] == name],
                                    expected_rounds, expected_requests) for name in labels}
    result = {'builds': groups}
    for label in labels[1:]:
        comparisons = {}
        for condition in ('redis_off','redis_on'):
            before, after = groups[labels[0]][condition], groups[label][condition]
            comparisons[condition] = {
                'qps_change_percent': (after['median_qps'] / before['median_qps'] - 1) * 100,
                'sampled_p95_change_percent': (after['median_sampled_p95_ms'] / before['median_sampled_p95_ms'] - 1) * 100}
        result[label+'_vs_'+labels[0]] = comparisons
    return result


def thread_comparison_order(counts, screen=False):
    require(len(counts) >= 2 and len(set(counts)) == len(counts) and all(n > 0 for n in counts),
            'thread counts must be distinct positive values, at least two')
    if screen:
        return [(n, False) for n in counts] + [(n, True) for n in reversed(counts)]
    require(len(counts) in (2, 3), 'formal thread comparison supports two or three configurations')
    if len(counts) == 2:
        return [(counts[1 if level == 2 else 0], flag) for level, flag in OPTIMIZATION_ORDER]
    order = []
    for shift in range(3):
        rotated = counts[shift:] + counts[:shift]
        order.extend((n, False) for n in rotated)
        order.extend((n, True) for n in reversed(rotated))
    return order


def measurement_requests_per_client(args):
    explicit = getattr(args, 'requests_per_client', None)
    if explicit is not None:
        require(isinstance(explicit, int) and not isinstance(explicit, bool) and explicit > 0,
                'requests per client must be a positive integer')
        if not args.smoke:
            return explicit
    screen = getattr(args, 'thread_screen', False) or getattr(args, 'pool_screen', False)
    return 100 if args.smoke else 5000 if screen else 10000


def run_conditions(args, config_hash):
    return {
        'local_config_sha256': config_hash,
        'affinity': sorted(os.sched_getaffinity(0)),
        'worker_threads': args.worker_threads,
        'redis_pool_size': args.redis_pool_size,
        'client_engine': args.client_engine,
        'http_poll_profile': args.http_poll_profile,
        'measured_requests_per_round': 200 * measurement_requests_per_client(args),
        'balanced': args.balanced,
        'allocation_bounds': allocation_bounds(200, 4, args.balance_tolerance_percent) if args.balanced else None,
    }


def validate_resume_conditions(previous, current, binaries):
    defaults = {'worker_threads': 120, 'redis_pool_size': 10, 'client_engine': 'threads',
                'http_poll_profile': 'legacy', 'measured_requests_per_round': 2000000}
    for key, value in current.items():
        require(previous.get(key, defaults.get(key)) == value, f'resume condition changed: {key}')
    for path in binaries:
        name = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
        require(previous['hashes'].get(name) == sha(path), f'resume executable or input changed: {name}')


def cpu_range_ids(value):
    first, last = map(int, value.split('-'))
    require(0 <= first <= last, 'invalid CPU range')
    return set(range(first, last + 1))


def timing_samples_match(worker, requests, redis_enabled, async_ping=False, event_submit=False):
    timings = worker['timings']
    dispatches = requests * (2 if redis_enabled and async_ping and not event_submit else 1)
    if any(timings[stage]['sample_count_total'] != dispatches or timings[stage]['invalid_total'] != 0
           for stage in ('queue_wait', 'processing')):
        return False
    redis = timings['redis_rate_limit']
    if redis_enabled:
        return redis['sample_count_total'] == requests and redis['invalid_total'] == 0
    require(redis['reason'] == 'disabled' and redis['sample_count_total'] is None,
            'Redis disabled condition still publishes timing samples')
    return True


def free_tcp_port():
    # Match INADDR_ANY; stay below the normal ephemeral range used by outbound clients.
    for port in TCP_PORTS:
        with socket.socket() as sock:
            try: sock.bind(('0.0.0.0', port))
            except OSError: continue
            return port
    raise ValueError('no free isolated TCP test port')


def closed(port):
    with socket.socket() as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(('127.0.0.1', port)) != 0


def redis_connection_counts(workers):
    inodes = {line.split()[9] for line in Path('/proc/net/tcp').read_text().splitlines()[1:]
              if line.split()[2] == '0100007F:18EB' and line.split()[3] == '01'}
    counts = {}
    for pid in workers:
        sockets = set()
        for fd in Path(f'/proc/{pid}/fd').iterdir():
            try: target = os.readlink(fd)
            except FileNotFoundError: continue
            if target.startswith('socket:['): sockets.add(target[8:-1])
        counts[str(pid)] = len(sockets & inodes)
    return counts


def stop_owned(process, ports, config=None):
    stop_process_group(process)
    require(all(closed(port) for port in ports), f'owned ports still occupied: {ports}')
    if config is not None:
        config.unlink(missing_ok=True)


def monitor_environment(environment, mode):
    return {k: v for k, v in environment.items()
            if mode != 'collector' or not k.startswith('EPOLL_MONITOR_DB_')}


def observe_monitor(port, mode):
    code, workers, _ = request(port, 'workers')
    require(code == 200 and workers['validity'] == 'complete' and
            all(w['resources']['cpu_percent'] is not None for w in workers['data']['workers']),
            'no complete CPU/RSS sample')
    code, events, _ = request(port, 'events')
    if mode == 'collector':
        require(code == 503 and events['code'] == 'event_store_disabled', 'database was not disabled')
    else:
        require(code == 200 and events['data']['detection']['status'] == 'running' and
                events['data']['detection']['store_status'] == 'ok', 'event detector/store not ready')
    return {'workers': workers, 'events': {'http_status': code, **events}}


def exploration_summary(runs):
    require(runs and all(r['successful'] == 2000000 and r['failed'] == r['not_attempted'] == 0
                        for r in runs), 'exploratory workload incomplete or failed')
    groups = {}
    for mode in dict.fromkeys(r['mode'] for r in runs):
        group = [r for r in runs if r['mode'] == mode]
        groups[mode] = {'rounds': len(group), 'median_qps': statistics.median(r['qps'] for r in group),
                        'median_sampled_p95_ms': statistics.median(r['latency_ms']['p95'] for r in group),
                        'qps_range': [min(r['qps'] for r in group), max(r['qps'] for r in group)]}
    return {'groups': groups, 'acceptance_verdict': None,
            'interpretation': 'exploratory_only_not_formal_acceptance_or_proven_cause'}


def validate_allocation(allocation, metadata, count, warmup, tolerance):
    concurrency = metadata.get('load_concurrency', 200)
    bounds = allocation_bounds(concurrency, len(metadata['workers']), tolerance)
    require(all(allocation.get(k) == v for k, v in bounds.items()), 'allocation bounds mismatch')
    expected = {str(w['pid']) for w in metadata['workers']}
    verified = allocation['verified_counts']
    require(set(verified) == {'before_warmup', 'after_warmup', 'after_measurement'},
            'missing allocation verification phase')
    prepared = allocation['preparation_verified_counts']
    for counts in [prepared, *verified.values()]:
        require(set(counts) == expected and sum(counts.values()) == concurrency and
                all(bounds['min_connections_per_worker'] <= n <= bounds['max_connections_per_worker']
                    for n in counts.values()) and counts == prepared, 'balanced allocation changed or outside range')
    require(set(allocation['workers']) == expected, 'per-Worker request identities mismatch')
    for pid, worker in allocation['workers'].items():
        connections = prepared[pid]
        require(worker['connections'] == connections and worker['attempted'] == worker['successful'] == connections * count
                and worker['failed'] == 0 and worker['warmup_successful'] == connections * warmup,
                'per-Worker balanced requests incomplete')


def poll_monitor(port, process, database, client_cpus, stopped, records, errors, state, mode='full',
                 profile='dashboard'):
    # Match the load generator; expanded-CPU tests may deliberately overlap TCP CPUs.
    os.sched_setaffinity(0, client_cpus)
    previous, before = {}, time.monotonic()
    while not stopped.is_set():
        try:
            now = time.monotonic()
            targets = [('monitor_db', database.process.pid)]
            if process is not None:
                targets.append(('monitor', process.pid))
            resources, previous = sample_processes(targets,
                                                  previous, now - before, os.sysconf('SC_CLK_TCK'))
            before = now
            cycle = {'phase': state['phase'], 'boottime_sec': time.clock_gettime(time.CLOCK_BOOTTIME),
                     'processes': resources, 'responses': {}}
            for endpoint in HTTP_POLL_PROFILES[profile] if mode == 'full' else ():
                code, value, _ = request(port, endpoint)
                require(code == 200, f'{endpoint} HTTP {code}')
                if endpoint != 'events':
                    require(value['validity'] == 'complete', f'{endpoint} incomplete')
                else:
                    require(value['data']['detection']['status'] == 'running', 'event detector not running')
                cycle['responses'][endpoint] = value
            records.append(cycle)
        except Exception as exc:
            errors.append(str(exc))
            stopped.set()
        stopped.wait(2)


def run_round(args, root, index, mode, environment, database, redis_enabled=True):
    concurrency = getattr(args, 'load_concurrency', 200)
    client_processes = getattr(args, 'client_processes', 6)
    client_engine = getattr(args, 'client_engine', 'threads')
    poll_profile = getattr(args, 'http_poll_profile', 'dashboard')
    connection_ramp_ms = getattr(args, 'connection_ramp_ms', 0)
    server_cpus = getattr(args, 'server_cpus', '0-3')
    client_cpus = getattr(args, 'client_cpus', '4-11')
    server_ids, client_ids = cpu_range_ids(server_cpus), cpu_range_ids(client_cpus)
    source = args.binary.with_name('nginx.conf').read_bytes()
    if getattr(args, 'local_config_sha256', None) is not None:
        require(hashlib.sha256(source).hexdigest() == args.local_config_sha256, 'TCP source configuration changed')
    require(0 < concurrency <= 2000 and 0 < client_processes <= concurrency, 'invalid load dimensions')
    require((server_ids | client_ids) <= os.sched_getaffinity(0), 'requested CPUs are not available')
    allocation_bounds(concurrency, 4, args.balance_tolerance_percent)
    label = ('redis_on' if redis_enabled else 'redis_off') if getattr(args, 'redis_limit_comparison', False) else mode
    if getattr(args, 'optimization', None): label = args.optimization + '-' + label
    directory = root / f'{index:02d}-{label}'
    directory.mkdir(mode=0o700)
    port, http_port = free_tcp_port(), free_port()
    while http_port == port:
        http_port = free_port()
    config = directory / 'nginx.conf'
    worker_threads = getattr(args, 'worker_threads', 120)
    pool_size = getattr(args, 'redis_pool_size', 10)
    config.write_text(configure(source.decode(), port, mode, redis_enabled, worker_threads, pool_size))
    config.chmod(0o600)
    write(directory/'startup.json', {'tcp_port':port, 'http_port':http_port, 'binary_sha256':sha(args.binary)})
    records, errors, results, state = [], [], {}, {'phase': 'startup'}
    has_monitor = mode in ('collector', 'events', 'full')
    monitor = None
    with ExitStack() as cleanup:
        console = cleanup.enter_context((directory / 'tcp.log').open('wb'))
        tcp = start_process_group(['taskset', '-c', server_cpus, str(args.binary)], cwd=directory,
                                  stdout=console, stderr=subprocess.STDOUT)
        cleanup.callback(stop_owned, tcp, [port], config)
        def ready():
            require(tcp.poll() is None, f'TCP startup failed: {directory}')
            log = directory / 'server.log'
            return log.exists() and log.read_text(errors='replace').count('【worker进程】启动') == 4
        wait_for(ready, timeout=30)
        workers = children(tcp.pid)
        require(len(workers) == 4, 'expected four owned Workers')
        metadata = {'worker_threads': worker_threads, 'redis_pool_size': pool_size, 'mode': mode, 'optimization': getattr(args, 'optimization', None), 'binary_sha256': sha(args.binary), 'redis_rate_limit_enabled': redis_enabled, 'tcp_port': port, 'master_pid': tcp.pid, 'master_start_ticks': identity(tcp.pid),
                    'workers': [{'pid': pid, 'start_ticks': identity(pid)} for pid in workers],
                    'server_cpus': server_cpus, 'client_cpus': client_cpus, 'monitor_cpus': server_cpus if has_monitor else None,
                    'load_concurrency': concurrency, 'client_processes': client_processes, 'client_engine': client_engine,
                    'connection_ramp_ms': connection_ramp_ms,
                    'monitor_db_enabled': mode in ('events', 'full'), 'http_polling': mode == 'full',
                    'http_poll_endpoints': HTTP_POLL_PROFILES[poll_profile] if mode == 'full' else (),
                    'monitor_pid': None, 'commands': {}}
        observed_affinity = {str(pid): sorted(os.sched_getaffinity(pid)) for pid in workers}
        require(all(set(ids) == server_ids for ids in observed_affinity.values()), 'actual Worker CPU set mismatch')
        metadata['observed_worker_cpu_sets'] = observed_affinity
        if mode != 'off':
            def publishers_ready():
                samples = [json.loads(p.read_text()) for p in (directory / 'metrics').glob('worker-*.json')]
                return len(samples) == 4 and all(s['sequence'] >= 2 for s in samples)
            wait_for(publishers_ready, timeout=10)
        expected_threads = getattr(args, 'expected_worker_total_threads', None)
        if getattr(args, 'thread_counts', None) or expected_threads is not None:
            totals = {str(pid): int(next(line.split()[1] for line in Path(f'/proc/{pid}/status').read_text().splitlines()
                                        if line.startswith('Threads:'))) for pid in workers}
            require(all(total == (expected_threads if expected_threads is not None else worker_threads + 5)
                        for total in totals.values()), 'actual Worker thread count mismatch')
            metadata['observed_worker_total_threads'] = totals
        if has_monitor:
            manifest = next((directory / 'metrics').glob('master-*.json'))
            output = cleanup.enter_context((directory / 'http.log').open('wb'))
            monitor = start_process_group(['taskset', '-c', server_cpus, str(args.monitor), str(manifest), str(http_port)],
                                          cwd=directory, env=monitor_environment(environment, mode), stdout=output, stderr=subprocess.STDOUT)
            cleanup.callback(stop_owned, monitor, [http_port])
            metadata.update(monitor_pid=monitor.pid, monitor_start_ticks=identity(monitor.pid), http_port=http_port)
            def monitor_ready():
                require(monitor.poll() is None, f'monitor startup failed: {directory}')
                try:
                    observe_monitor(http_port, mode)
                    return True
                except (OSError, ValueError):
                    return False
            wait_for(monitor_ready, timeout=20)
            write(directory / 'monitor-before.json', observe_monitor(http_port, mode))
            if (index <= 3 or index == getattr(args, 'resume_start_index', None)) and mode in ('events', 'full'):
                key = upload(f'http://127.0.0.1:{http_port}', json.loads(args.report.read_text()), TOKEN)
                code, stored, _ = request(http_port, f'experiments/{key}')
                require(code == 200, 'real existing experiment write/read failed')
                write(directory / 'import-readback.json', stored)
        if mode == 'full' or args.explore or args.balanced:
            stopped = threading.Event()
            thread = threading.Thread(target=poll_monitor, args=(
                http_port, monitor, database, client_ids, stopped, records, errors, state, mode, poll_profile))
            def stop_polling():
                stopped.set()
                thread.join(timeout=12)
                require(not thread.is_alive(), 'polling thread still alive; preserve evidence')
                write(directory / 'http-samples.json', {'samples': records, 'errors': errors,
                      'measured_process_summary': process_summary([r for r in records if r['phase'] == 'measured'])})
            cleanup.callback(stop_polling)
            thread.start()
        phases = [('measured', measurement_requests_per_client(args))] if args.balanced else [
            ('warmup', 50 if args.smoke else 500), ('measured', 100 if args.smoke else 10000)]
        allocation = None
        for phase, count in phases:
            state['phase'] = phase
            load = ['taskset', '-c', client_cpus, sys.executable, str(ROOT / 'testscript/tcp_stress_test.py'),
                    '--port', str(port), '--timeout', '5', '--concurrency', str(concurrency), '--processes', str(client_processes),
                    '--requests-per-client', str(count), '--source-ip', '127.0.3.1', '--receive-mode', 'into',
                    '--validation-mode', 'strict', '--socket-mode', 'kernel-timeout', '--latency-mode', 'sampled',
                    '--latency-sample-every', '100', '--label', f'{index}-{mode}-{phase}', '--build-mode', 'debug',
                    '--server-workers', '4', '--worker-threads', str(worker_threads), '--rate-limit-mode', 'enabled' if redis_enabled else 'disabled',
                    '--json-out', str(directory / f'{phase}.json')]
            if args.balanced:
                load += ['--balance-context', str(directory / 'context.json'), '--warmup-per-client', '50' if args.smoke else '500']
                load += ['--balance-tolerance-percent', str(args.balance_tolerance_percent)]
                load += ['--client-engine', client_engine]
                if connection_ramp_ms:
                    load += ['--connection-ramp-ms', str(connection_ramp_ms)]
                metadata['timing_basis'] = 'balanced_preconnected_barrier_v1'
            command = [sys.executable, str(ROOT / 'testscript/performance_sampler.py'), '--master-pid', str(tcp.pid),
                       '--label', f'{index}-{mode}-{phase}', '--interval', '0.5', '--log', str(directory / 'server.log'),
                       '--output', str(directory / f'{phase}-resources.json'), '--', *load]
            metadata['commands'][phase] = command
            write(directory / 'context.json', metadata)
            with (directory / f'{phase}.log').open('wb') as output:
                run_process_group(command, stdout=output, stderr=subprocess.STDOUT, timeout=300)
            raw = json.loads((directory / f'{phase}.json').read_text())
            result = raw['result']
            require(result['successful'] == concurrency * count and result['failed'] == result['not_attempted'] == 0,
                    f'request failures: {directory}/{phase}.json')
            require(not errors, f'monitor polling errors: {errors}')
            results[phase] = result
            if args.balanced:
                allocation = raw['allocation']
                validate_allocation(allocation, metadata, count, 50 if args.smoke else 500,
                                    args.balance_tolerance_percent)
        if mode == 'off':
            require(not (directory / 'metrics').exists(), 'off condition generated snapshots')
        else:
            samples = [json.loads(p.read_text()) for p in (directory / 'metrics').glob('worker-*.json')]
            require(len(samples) == 4 and all(s['sequence'] >= 2 for s in samples), 'publisher did not sample repeatedly')
        if mode == 'full' or args.explore or args.balanced:
            stop_polling()
            require(not errors, f'monitor polling errors: {errors}')
        if has_monitor:
            if getattr(args, 'redis_limit_comparison', False):
                def counters_ready():
                    observed = observe_monitor(http_port, mode)
                    for worker in observed['workers']['data']['workers']:
                        n = allocation['workers'][str(worker['pid'])]['successful'] + allocation['workers'][str(worker['pid'])]['warmup_successful']
                        if not timing_samples_match(worker, n, redis_enabled, getattr(args, 'redis_async_ping', False),
                                                    getattr(args, 'redis_event_submit', False)):
                            return None
                    return observed
                write(directory / 'monitor-after.json', wait_for(counters_ready))
            else:
                write(directory / 'monitor-after.json', observe_monitor(http_port, mode))
        if mode == 'full':
            worker_endpoint = 'workers' if poll_profile == 'legacy' else 'snapshot'
            require(records and all(w['resources']['cpu_percent'] is not None
                    for w in records[-1]['responses'][worker_endpoint]['data']['workers']), 'no usable CPU/RSS monitoring sample')
        if getattr(args, 'pool_sizes', None):
            text = (directory/'server.log').read_text(errors='replace')
            require(re.findall(r'Redis池大小=(\d+)', text) == [str(pool_size)] * 4, 'configured Redis pool size not observed in Workers')
            counts = redis_connection_counts(workers)
            require(all((0 < n <= pool_size) if redis_enabled else n == 0 for n in counts.values()),
                    'actual Redis connections outside configured pool bound')
            metadata['observed_redis_connections'] = counts
            write(directory/'context.json', metadata)
        if getattr(args, 'expected_redis_connections', None) is not None:
            counts = redis_connection_counts(workers)
            require(all(n == args.expected_redis_connections for n in counts.values()),
                    'actual Redis connections mismatch frozen mode')
            metadata['observed_redis_connections'] = counts
            metadata['redis_async_ping'] = getattr(args, 'redis_async_ping', False)
            write(directory/'context.json', metadata)
        tcp.send_signal(signal.SIGTERM)
        require(tcp.wait(timeout=30) == 0, 'TCP normal shutdown failed')
    require(all(not Path(f'/proc/{pid}').exists() for pid in workers), 'owned Worker remains after cleanup')
    write(directory / 'cleanup.json', {'confirmed': True, 'tcp_port_closed': closed(port),
                                      'config_removed': not config.exists(), 'worker_pids': workers})
    measured = {'worker_threads': worker_threads, 'redis_pool_size': pool_size, 'mode': mode, 'optimization': getattr(args, 'optimization', None), 'redis_rate_limit_enabled': redis_enabled, 'directory': directory.name, **results['measured']}
    if allocation is not None:
        measured['worker_load'] = allocation['workers']
    print(f"PASS {directory.name}: QPS={measured['qps']}, P95={measured['latency_ms']['p95']} ms; cleanup confirmed", flush=True)
    time.sleep(1)
    return measured


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, default=ROOT / 'server/nginx')
    parser.add_argument('--monitor', type=Path, default=ROOT / 'monitor/build/epoll-monitor')
    parser.add_argument('--report', type=Path, required=True, help='existing real experiment report for DB preflight')
    parser.add_argument('--output', type=Path, default=ROOT / 'artifacts')
    parser.add_argument('--smoke', action='store_true', help='three short conditions; never formal acceptance')
    parser.add_argument('--explore', nargs='+', choices=EXPLORATION_MODES,
                        help='explicit exploratory conditions/order; same load, no formal verdict')
    parser.add_argument('--balanced', action='store_true', help='verified per-Worker connections, embedded warmup and barrier timing')
    parser.add_argument('--client-engine', choices=('threads', 'event-loop'), default='threads',
                        help='client I/O engine for balanced runs')
    parser.add_argument('--http-poll-profile', choices=HTTP_POLL_PROFILES,
                        help='full-mode polling (default: dashboard for new runs, original profile for resumes)')
    parser.add_argument('--balance-tolerance-percent', type=float, default=0,
                        help='per-Worker tolerance in percent; 0 preserves the exact-quota baseline')
    parser.add_argument('--redis-limit-comparison', action='store_true', help='six frozen Redis off/on rounds; full monitoring in both conditions')
    parser.add_argument('--o2-binary', type=Path, help='with --redis-limit-comparison, compare O0 --binary and isolated O2 binary in 12 frozen rounds')
    parser.add_argument('--resume', type=Path, help='resume a failed optimization comparison after checking frozen binaries and completed rounds')
    parser.add_argument('--candidate-binary', type=Path, help='same-O2 implementation comparison against --binary; labels baseline/candidate')
    parser.add_argument('--worker-threads', type=int, default=120, help='business threads per Worker; default preserves historical runs')
    parser.add_argument('--thread-counts', type=int, nargs='+', help='compare business thread counts using one frozen binary')
    parser.add_argument('--thread-screen', action='store_true', help='one million requests per thread/Redis condition; exploration only')
    parser.add_argument('--redis-pool-size', type=int, default=10, help='Redis connections per Worker; default preserves existing runs')
    parser.add_argument('--pool-sizes', type=int, nargs='+', help='compare Redis pool sizes using one frozen binary and fixed business threads')
    parser.add_argument('--pool-screen', action='store_true', help='one million requests per pool/Redis condition; exploration only')
    args = parser.parse_args()
    require(args.balanced or args.client_engine == 'threads', '--client-engine event-loop requires --balanced')
    require(args.worker_threads > 0, 'worker threads must be positive')
    require(args.redis_pool_size > 0, 'Redis pool size must be positive')
    require(not (args.pool_sizes and args.thread_counts), 'cannot change pools and threads in the same comparison')
    require(not args.pool_screen or args.pool_sizes, '--pool-screen requires --pool-sizes')
    require(not args.pool_sizes or (args.redis_limit_comparison and not args.candidate_binary and not args.o2_binary),
            'pool comparison requires Redis comparison and cannot mix binary comparisons')
    require(not args.pool_screen or not args.resume, 'cannot resume a pool screen')
    require(not args.thread_screen or args.thread_counts, '--thread-screen requires --thread-counts')
    require(not args.thread_counts or (args.redis_limit_comparison and not args.candidate_binary and not args.o2_binary),
            'thread comparison requires Redis comparison and cannot mix binary comparisons')
    require(not args.thread_screen or not args.resume, 'cannot resume a thread screen')
    counts = args.pool_sizes or args.thread_counts
    count_prefix = 'pool' if args.pool_sizes else 'threads'
    screen_only = args.pool_screen or args.thread_screen
    configuration_order = thread_comparison_order(counts, screen_only) if counts else None
    require(not (args.candidate_binary and args.o2_binary), 'choose --candidate-binary or --o2-binary')
    args.comparison_labels = tuple(f'{count_prefix}_{n}' for n in counts) if counts else ('baseline','candidate') if args.candidate_binary else ('O0','O2')
    if args.candidate_binary: args.o2_binary = args.candidate_binary
    require(args.balanced or args.balance_tolerance_percent == 0, 'balance tolerance requires --balanced')
    if args.balanced:
        allocation_bounds(200, 4, args.balance_tolerance_percent)
    require(not args.redis_limit_comparison or (args.balanced and not args.explore), 'Redis comparison requires --balanced and no --explore')
    require(not args.resume or args.o2_binary or counts, '--resume requires binary, thread or pool comparison')
    require(not args.o2_binary or args.redis_limit_comparison, '--o2-binary requires --redis-limit-comparison')
    order = ('full',) * (2 if args.smoke else 6) if args.redis_limit_comparison else (args.explore or (ORDER[:3] if args.smoke else ORDER))
    scope = ('exploratory_smoke' if args.smoke else 'exploratory_decomposition') if args.explore else ('smoke' if args.smoke else 'formal')
    if args.balanced:
        scope = 'balanced_smoke' if args.smoke else ('balanced_exploration' if args.explore else 'balanced_formal')
    if args.redis_limit_comparison:
        scope = 'redis_comparison_smoke' if args.smoke else 'redis_comparison_formal'
    if args.o2_binary:
        scope = ('implementation_comparison_smoke' if args.smoke else 'implementation_comparison_formal') if args.candidate_binary else ('optimization_comparison_smoke' if args.smoke else 'optimization_comparison_formal')
        order = ('full',) * (4 if args.smoke else 12)
        args.o2_binary = args.o2_binary.resolve(strict=True)
    if configuration_order:
        if args.smoke: configuration_order = thread_comparison_order(counts, True)
        kind = 'pool' if args.pool_sizes else 'thread'
        scope = kind+'_comparison_smoke' if args.smoke else kind+'_screen' if screen_only else kind+'_comparison_formal'
        order = ('full',) * len(configuration_order)
    for key in ('binary', 'monitor', 'report'):
        setattr(args, key, getattr(args, key).resolve(strict=True))
    require(not args.o2_binary or args.o2_binary.parent == args.binary.parent, 'both builds must share the same local configuration directory')
    report = json.loads(args.report.read_text())
    require(isinstance(report.get('benchmark'), dict) and 'result' in report['benchmark'] and
            isinstance(report.get('context'), dict), 'invalid existing experiment report')
    require(set(range(12)).issubset(os.sched_getaffinity(0)), 'requires CPUs 0-11, matching baseline placement')
    require(closed(6379), '6379 already occupied; do not touch existing Redis')
    args.output.mkdir(parents=True, exist_ok=True)
    local_config_hash = sha(args.binary.with_name('nginx.conf'))
    args.local_config_sha256 = local_config_hash
    prior_runs = []
    if args.resume:
        require(not args.smoke, 'cannot resume a smoke comparison')
        root = args.resume.resolve(strict=True)
        previous = json.loads((root/'manifest.json').read_text())
        args.http_poll_profile = args.http_poll_profile or previous.get('http_poll_profile', 'legacy')
        require(args.http_poll_profile in HTTP_POLL_PROFILES, 'invalid original HTTP polling profile')
        inputs = [args.binary, args.monitor, args.report]
        if args.o2_binary:
            inputs.append(args.o2_binary)
        conditions = run_conditions(args, local_config_hash)
        validate_resume_conditions(previous, conditions, inputs)
        require(previous['scope'] == scope and (previous.get('pool_order' if args.pool_sizes else 'thread_order') == [list(x) for x in configuration_order] if configuration_order else
                previous['optimization_order'] == [list(x) for x in OPTIMIZATION_ORDER]), 'resume order/scope mismatch')
        for name, expected in previous['hashes'].items():
            if name == str(Path(__file__).resolve().relative_to(ROOT)): continue
            require(sha(ROOT/name) == expected, 'resume frozen input changed: '+name)
        require(not (root/'resume-owned-services.json').exists(), 'a resume session already has evidence; inspect before another resume')
        prior_runs = json.loads((root/'runs.json').read_text())
        require(0 < len(prior_runs) < (len(configuration_order) if configuration_order else 12), 'no partial comparison to resume')
        for index, run in enumerate(prior_runs):
            level, flag = configuration_order[index] if configuration_order else OPTIMIZATION_ORDER[index]
            label = f'{count_prefix}_{level}' if configuration_order else args.comparison_labels[1 if level==2 else 0]
            require(run['optimization'] == label and run['redis_rate_limit_enabled'] == flag and
                    run['successful'] == conditions['measured_requests_per_round'] and
                    run['failed'] == run['not_attempted'] == 0,
                    'invalid completed resume round')
            if args.o2_binary:
                expected_binary = args.o2_binary if level == 2 else args.binary
                context = json.loads((root / run['directory'] / 'context.json').read_text())
                require(context.get('binary_sha256') == sha(expected_binary), f'resume binary role changed: {label}')
            if args.pool_sizes:
                require(run['redis_pool_size'] == level and run['worker_threads'] == args.worker_threads,
                        'completed pool round configuration mismatch')
            require(json.loads((root/run['directory']/'cleanup.json').read_text())['confirmed'], 'completed round cleanup unconfirmed')
        args.resume_start_index = len(prior_runs) + 1
        level, flag = configuration_order[len(prior_runs)] if configuration_order else OPTIMIZATION_ORDER[len(prior_runs)]
        label = f'{count_prefix}_{level}' if configuration_order else args.comparison_labels[1 if level==2 else 0]
        failed = root/f'{args.resume_start_index:02d}-{label}-redis_{"on" if flag else "off"}'
        if failed.exists():
            require(not (failed/'measured.json').exists(), 'failed round has workload output; inspect before resuming')
            failed.rename(failed.with_name(failed.name+'-startup-failed'))
    else:
        args.http_poll_profile = args.http_poll_profile or 'dashboard'
        conditions = run_conditions(args, local_config_hash)
        root = Path(tempfile.mkdtemp(prefix=f'monitor-overhead-{scope}-', dir=args.output.resolve()))
    root.chmod(0o700)
    files = [args.binary, args.monitor, args.report, Path(__file__).resolve(),
             ROOT / 'testscript/tcp_stress_test.py', ROOT / 'testscript/performance_sampler.py',
             ROOT / 'testscript/benchmark_worker_snapshot.py', ROOT / 'testscript/process_group.py',
             ROOT / 'testscript/test_stage3_live.py', ROOT / 'testscript/test_shutdown.py']
    if args.o2_binary:
        files += [args.o2_binary, ROOT/'server/common.mk', ROOT/'server/config.mk', ROOT/'server/makefile']
    if args.balanced:
        files += [ROOT / 'testscript/balanced_load.py']
    if args.client_engine == 'event-loop':
        files += [ROOT / 'testscript/event_ping_load.py']
    write(root / ('resume-manifest.json' if args.resume else 'manifest.json'), {'scope': scope,
          'git_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
          'system': platform.platform(), 'python': platform.python_version(),
          'hashes': {str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p): sha(p) for p in files},
          **conditions, 'thread_counts': args.thread_counts, 'pool_sizes': args.pool_sizes,
          'thread_order': configuration_order if args.thread_counts else None,
          'pool_order': configuration_order if args.pool_sizes else None, 'screen_only': screen_only,
          'meminfo_before': Path('/proc/meminfo').read_text(), 'order': list(order),
          'redis_rate_limit_order': [flag for _,flag in configuration_order] if configuration_order else [flag for _,flag in OPTIMIZATION_ORDER[:len(order)]] if args.o2_binary else list(REDIS_ORDER[:len(order)]) if args.redis_limit_comparison else None,
          'optimization_order': list(OPTIMIZATION_ORDER[:len(order)]) if args.o2_binary else None,
          'comparison_labels': args.comparison_labels if args.o2_binary or configuration_order else None,
          'targets': None if args.explore or args.redis_limit_comparison else {'qps_drop_percent_max': 5, 'sampled_p95_increase_percent_max': 10, 'request_failures': 0},
          'mode_features': {mode: {'monitor': mode in ('collector', 'events', 'full'),
                                  'monitor_db_enabled': mode in ('events', 'full'),
                                  'http_polling': mode == 'full',
                                  'http_poll_endpoints': HTTP_POLL_PROFILES[args.http_poll_profile] if mode == 'full' else ()}
                            for mode in order},
          'limitations': ['same-host Debug Ping, no production capacity claim', 'no AI requests or fault-injection load',
                         'Redis/monitoring MySQL inherit runner affinity; TCP/monitor share CPUs 0-3',
                         'recorded HTTP endpoints polled every two seconds, no interactive browser',
                         'historical baseline is context only, not the comparison denominator']})
    print(f'Evidence: {root}', flush=True)
    runs = list(prior_runs)
    completed = len(prior_runs)
    with ExitStack() as cleanup:
        output = cleanup.enter_context((root / ('resume-redis.log' if args.resume else 'redis.log')).open('ab' if args.resume else 'wb'))
        redis = start_process_group(['redis-server', '--bind', '127.0.0.1', '--port', '6379', '--save', '',
                                    '--appendonly', 'no', '--daemonize', 'no', '--dir', str(root)],
                                   stdout=output, stderr=subprocess.STDOUT)
        cleanup.callback(stop_owned, redis, [6379])
        def redis_ready():
            require(redis.poll() is None, 'private Redis failed to start')
            return subprocess.run(['redis-cli', 'PING'], capture_output=True, timeout=3).stdout.strip() == b'PONG'
        wait_for(redis_ready)
        database = TestDatabase(root / ('resume-database' if args.resume else 'database'))
        environment = database.__enter__()
        cleanup.callback(database.__exit__, None, None, None)
        # Ignore inherited endpoint/threshold overrides to make all rounds reproducible.
        environment = {k: v for k, v in environment.items() if not k.startswith(('EPOLL_DIAG', 'EPOLL_MONITOR_EVENT_',
                       'EPOLL_MONITOR_RECEIVE_', 'EPOLL_MONITOR_SEND_'))}
        subprocess.run(database.admin, input="GRANT SELECT,INSERT,UPDATE ON epoll_monitor_test.monitor_event TO 'monitor_test'@'127.0.0.1';",
                       text=True, capture_output=True, check=True, timeout=10)
        write(root / ('resume-owned-services.json' if args.resume else 'owned-services.json'), {'redis_pid': redis.pid, 'redis_start_ticks': identity(redis.pid),
              'redis_port': 6379, 'mysql_pid': database.process.pid, 'mysql_start_ticks': identity(database.process.pid),
              'mysql_port': environment['EPOLL_MONITOR_DB_PORT'], 'mysql_data_root': str(database.root)})
        for index, mode in enumerate(order, 1):
            if index <= completed: continue
            require(redis.poll() is None and database.process.poll() is None, 'owned dependency exited')
            round_args = argparse.Namespace(**vars(args))
            if configuration_order:
                count, redis_enabled = configuration_order[index - 1]
                if args.pool_sizes: round_args.redis_pool_size = count
                else: round_args.worker_threads = count
                round_args.optimization = f'{count_prefix}_{count}'
            elif args.o2_binary:
                level, redis_enabled = OPTIMIZATION_ORDER[index - 1]
                round_args.binary = args.o2_binary if level == 2 else args.binary
                round_args.optimization = args.comparison_labels[1 if level==2 else 0]
            else:
                redis_enabled = REDIS_ORDER[index - 1] if args.redis_limit_comparison else True
            runs.append(run_round(round_args, root, index, mode, environment, database, redis_enabled))
            write(root / 'runs.json', runs)
    require(sha(args.binary.with_name('nginx.conf')) == local_config_hash, 'local config changed')
    require(closed(int(environment['EPOLL_MONITOR_DB_PORT'])) and not database.root.exists(),
            'private database port/directory cleanup incomplete')
    summary = {'scope': scope, 'runs': runs, 'cleanup_confirmed': True,
               'local_config_unchanged': True,
               'groups': None if args.smoke else (summarize_optimization(runs,args.comparison_labels, 1 if screen_only else 3,
                   1000000 if screen_only else 2000000) if configuration_order else summarize_optimization(runs,args.comparison_labels) if args.o2_binary else summarize_redis(runs) if args.redis_limit_comparison else
                   exploration_summary(runs) if args.explore else summarize(runs))}
    write(root / 'summary.json', summary)
    print(json.dumps({k: v for k, v in summary.items() if k != 'runs'}, indent=2), flush=True)


if __name__ == '__main__':
    main()
