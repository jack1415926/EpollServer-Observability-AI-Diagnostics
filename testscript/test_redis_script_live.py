#!/usr/bin/env python3
"""Owned TCP/Redis checks for cached rate-limit scripts; never modify an existing Redis."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import subprocess

from process_group import start_process_group, stop_process_group
from protocol import require, recv_pkg, send_pkg
from test_http_monitor import identity, wait_for
from test_shutdown import children, configure, connect
from benchmark_monitor_overhead import closed, free_tcp_port

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--pool-size', type=int, help='override pool size; invalid values exercise the product fallback to 10')
    parser.add_argument('--stream', action='store_true', help='enable Ping admission with a fixed Redis I/O owner')
    parser.add_argument('--async-ping', action='store_true', help='enable stream and return business workers during Ping admission')
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    root = args.output.resolve(); root.mkdir(mode=0o700, parents=True, exist_ok=False)
    source = (ROOT/'server/nginx.conf').read_text()
    config_hash = hashlib.sha256(source.encode()).hexdigest()
    require(closed(6379), '6379 occupied; leave existing Redis untouched')
    owned, checks, redis = [], {}, None
    redis_ticks = None

    def start_redis():
        nonlocal redis, redis_ticks
        require(closed(6379), 'Redis port occupied before owned startup')
        with (root/f'redis-{len(owned)}.log').open('wb') as log:
            redis = start_process_group(['redis-server', '--bind', '127.0.0.1', '--port', '6379',
                '--save', '', '--appendonly', 'no', '--dir', str(root)], stdout=log, stderr=subprocess.STDOUT)
        redis_ticks = identity(redis.pid)
        owned.append({'process': redis, 'pid': redis.pid, 'start_ticks': redis_ticks, 'port': 6379})
        def ready():
            try:
                return command('PING') == 'PONG'
            except subprocess.CalledProcessError:
                return False
        wait_for(ready)

    def command(*words):
        require(redis is not None and redis.poll() is None and identity(redis.pid) == redis_ticks,
                'owned Redis identity changed')
        run = subprocess.run(['redis-cli', '--raw', *words], check=True, capture_output=True, text=True, timeout=5)
        return run.stdout.strip()

    def calls():
        return {name: int(count) for name, count in re.findall(r'cmdstat_([^:]+):calls=(\d+)', command('INFO', 'commandstats'))}

    def ping(port, ip, count=1):
        with connect(port, ip) as client:
            for _ in range(count):
                send_pkg(client, 0, b'')
                require(recv_pkg(client) == (0, b''), 'Ping failed')

    @contextmanager
    def tcp(name, enabled=True, limit=100000, window=60):
        directory = root/name; directory.mkdir(mode=0o700)
        port = free_tcp_port(); metrics = directory/'metrics'; config = directory/'nginx.conf'
        overrides = {'WorkerProcesses': 1, 'ProcMsgRecvWorkThreadCount': 8,
            'WorkerSnapshotEnable': 1, 'WorkerSnapshotDirectory': str(metrics),
            'RedisRateLimitEnable': int(enabled), 'RedisRateLimitWindowSec': window,
            'RedisRateLimitMaxRequests': limit, 'Sock_FloodAttackKickEnable': 0,
            'RedisRateLimitStreamEnable': int(args.stream or args.async_ping),
            'RedisRateLimitAsyncEnable': int(args.async_ping)}
        if args.pool_size is not None: overrides['RedisPoolSize'] = args.pool_size
        lines = [line for line in configure(source, port).splitlines()
                 if not ((m := re.match(r'\s*([A-Za-z0-9_]+)\s*=', line)) and m[1] in overrides)]
        config.write_text('\n'.join(lines+[f'{k} = {v}' for k, v in overrides.items()])+'\n'); config.chmod(0o600)
        with (directory/'console.log').open('wb') as log:
            process = start_process_group([str(binary)], cwd=directory, stdout=log, stderr=subprocess.STDOUT)
        record = {'process': process, 'pid': process.pid, 'start_ticks': identity(process.pid), 'port': port}
        owned.append(record)
        workers = []
        try:
            def ready():
                require(process.poll() is None, 'TCP exited during startup')
                return list(metrics.glob('worker-*.json'))
            wait_for(ready, timeout=30); workers = children(process.pid)
            require(len(workers) == 1, 'expected one Worker')
            if args.pool_size is not None:
                expected = args.pool_size if args.pool_size > 0 else 10
                require(re.findall(r'Redis池大小=(\d+)', (directory/'server.log').read_text()) == [str(expected)],
                        'Redis pool size/fallback not observed')
            yield port
        finally:
            stop_process_group(process)
            require(all(not Path(f'/proc/{pid}').exists() for pid in workers) and closed(port),
                    'TCP cleanup incomplete; preserve config')
            config.unlink(); record['worker_pids'] = workers; record['cleanup_confirmed'] = True

    try:
        with tcp('late-redis') as port:
            ping(port, '127.0.14.1'); checks['startup_unavailable_fail_open'] = True
            start_redis(); before = calls()
            with ThreadPoolExecutor(max_workers=16) as pool:
                list(pool.map(lambda i: ping(port, f'127.0.18.{i+1}'), range(16)))
            require(calls().get('script|load', 0)-before.get('script|load', 0) == 1 and
                    all(command('GET', f'RateLimit:127.0.18.{i+1}') == '1' for i in range(16)),
                    'concurrent first use did not publish one script load')
            checks['concurrent_first_load'] = True
            ping(port, '127.0.14.1')
            require(command('GET', 'RateLimit:127.0.14.1') == '1', 'late script load failed')
            before = calls(); ping(port, '127.0.14.1', 10); after = calls()
            require(after.get('evalsha', 0)-before.get('evalsha', 0) == 10 and
                    after.get('script|load', 0) == before.get('script|load', 0) and after.get('eval', 0) == 0,
                    'steady path must use EVALSHA only')
            command('PEXPIRE', 'RateLimit:127.0.14.1', '20000'); ping(port, '127.0.14.1')
            require(0 < int(command('PTTL', 'RateLimit:127.0.14.1')) <= 20000, 'later request refreshed TTL')
            checks['steady_evalsha_and_fixed_window'] = True
            command('SCRIPT', 'FLUSH'); before = calls(); ping(port, '127.0.14.1'); after = calls()
            require(command('GET', 'RateLimit:127.0.14.1') == '13' and
                    after['evalsha']-before['evalsha'] == 2 and after['script|load']-before['script|load'] == 1,
                    'NOSCRIPT must load and retry without double increment')
            checks['flush_single_retry'] = True
            command('SCRIPT', 'FLUSH')
            with ThreadPoolExecutor(max_workers=16) as pool:
                list(pool.map(lambda i: ping(port, f'127.0.15.{i+1}', 20), range(16)))
            require(all(command('GET', f'RateLimit:127.0.15.{i+1}') == '20' for i in range(16)),
                    'concurrent recovery lost or duplicated increments')
            checks['concurrent_flush_320_exact_counts'] = True
            command('LPUSH', 'RateLimit:127.0.14.2', 'wrongtype'); before = calls(); ping(port, '127.0.14.2'); after = calls()
            require(after['evalsha']-before['evalsha'] == 1 and after['script|load'] == before['script|load'],
                    'non-NOSCRIPT error retried')
            checks['wrongtype_fail_open_without_retry'] = True
            stop_process_group(redis); require(closed(6379), 'Redis still active')
            ping(port, '127.0.14.3'); checks['runtime_unavailable_fail_open'] = True
            start_redis()
            # Existing pooled sockets may fail once after restart; that follows the original fail-open policy.
            recovered = False
            for _ in range(20):
                ping(port, '127.0.14.4')
                if command('GET', 'RateLimit:127.0.14.4'):
                    recovered = True; break
            require(recovered, 'Redis restart did not recover')
            checks['restart_recovery'] = True
        before = calls()
        with tcp('threshold', limit=3, window=2) as port:
            require(calls()['script|load']-before['script|load'] == 1, 'startup did not preload script')
            checks['startup_preload'] = True
            ping(port, '127.0.16.1', 3)
            with connect(port, '127.0.16.1') as client:
                client.settimeout(0.3); send_pkg(client, 0, b'')
                try:
                    recv_pkg(client)
                except (TimeoutError, ConnectionError):
                    pass
                else:
                    raise ValueError('over-limit request unexpectedly admitted')
            require(command('GET', 'RateLimit:127.0.16.1') == '4', 'threshold boundary changed')
            wait_for(lambda: command('EXISTS', 'RateLimit:127.0.16.1') == '0', timeout=5)
            ping(port, '127.0.16.1'); require(command('GET', 'RateLimit:127.0.16.1') == '1', 'window did not reset')
            checks['threshold_and_expiry'] = True
        before = calls()
        with tcp('disabled', enabled=False) as port:
            require(calls()['script|load'] == before['script|load'], 'disabled limiter preloaded script')
            before = calls(); ping(port, '127.0.17.1', 5); after = calls()
            require(after.get('evalsha') == before.get('evalsha') and command('EXISTS', 'RateLimit:127.0.17.1') == '0',
                    'disabled limiter contacted Redis')
            checks['disabled'] = True
    finally:
        if redis is not None:
            stop_process_group(redis)
        for item in owned:
            require(item['process'].group_stopped and closed(item['port']), 'owned resource not stopped')
        require(hashlib.sha256((ROOT/'server/nginx.conf').read_bytes()).hexdigest() == config_hash, 'local config changed')
        (root/'cleanup.json').write_text(json.dumps({'confirmed': True, 'resources': [
            {k: v for k, v in item.items() if k != 'process'} for item in owned]}, indent=2)+'\n')
    (root/'summary.json').write_text(json.dumps({'checks': checks, 'cleanup_confirmed': True,
        'async_ping': args.async_ping,
        'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(), 'config_sha256': config_hash}, indent=2)+'\n')
    print('PASS:', ', '.join(checks), '; owned resources exited', flush=True)


if __name__ == '__main__':
    main()
