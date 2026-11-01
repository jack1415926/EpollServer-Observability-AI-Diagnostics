#!/usr/bin/env python3
"""Exact request-counter checks against owned TCP instances; uses existing business MySQL."""
import argparse
import concurrent.futures
from contextlib import ExitStack
import hashlib
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from process_group import start_process_group, stop_process_group
from protocol import HEADER, recv_pkg, require, send_pkg
from test_http_monitor import TOKEN, free_port, wait_for, request
from test_shutdown import configure, connect, children

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')


def closed(port):
    with socket.socket() as sock:
        sock.settimeout(.2)
        return sock.connect_ex(('127.0.0.1', port)) != 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--tcp-only', action='store_true', help='minimal publisher preflight')
    parser.add_argument('--timings', action='store_true', help='also verify queue/processing histograms and window sample counts')
    parser.add_argument('--hold', action='store_true', help='hold first instance for browser QA, at most 300s')
    parser.add_argument('--binary', type=Path, default=ROOT/'server/nginx')
    args = parser.parse_args()
    args.binary = args.binary.resolve(strict=True)
    root = args.output.resolve() if args.output else Path(tempfile.mkdtemp(prefix='epoll-request-live-'))
    if args.output: root.mkdir(mode=0o700, parents=True, exist_ok=False)
    source = (ROOT/'server/nginx.conf').read_bytes()
    original_hash = hashlib.sha256(source).hexdigest()
    for name in ('first', 'restart'):
        directory = root/name; directory.mkdir(mode=0o700)
        port = free_port(); metrics = directory/'metrics'; config = directory/'nginx.conf'
        overrides = {'WorkerProcesses':1, 'WorkerSnapshotEnable':1, 'WorkerSnapshotDirectory':str(metrics),
                     'RedisRateLimitEnable':0, 'Sock_FloodAttackKickEnable':0}
        lines = []
        for line in configure(source.decode(), port).splitlines():
            match = re.match(r'\s*([A-Za-z0-9_]+)\s*=', line)
            if not match or match[1] not in overrides: lines.append(line)
        config.write_text('\n'.join(lines+[f'{k} = {v}' for k,v in overrides.items()])+'\n'); config.chmod(0o600)
        process = monitor = None; workers = []; http_port = None
        with (directory/'console.log').open('wb') as log:
            try:
                process = start_process_group([str(args.binary)], cwd=directory, stdout=log, stderr=subprocess.STDOUT)
                def snapshot():
                    require(process.poll() is None, f'TCP startup/operation failed: {directory}')
                    files = list(metrics.glob('worker-*.json'))
                    return json.loads(files[0].read_text()) if len(files)==1 else None
                initial = wait_for(snapshot, timeout=30)
                workers = children(process.pid)
                require(len(workers)==1, 'expected one owned Worker')
                require(initial['request_counters']=={'received_total':0,'completed_total':0,'protocol_errors_total':0}, 'new Worker counters not zero')
                write(directory/'initial.json',initial)
                if args.timings:
                    require(all(sum(initial['request_timings'][stage]['buckets'])==0 for stage in ('queue_wait','processing')), 'new timing histogram not zero')
                if name == 'first' and not args.tcp_only:
                    manifest = next(metrics.glob('master-*.json'))
                    http_port = free_port()
                    env = {k:v for k,v in os.environ.items() if not k.startswith(('EPOLL_MONITOR_', 'EPOLL_DIAG_'))}
                    env['EPOLL_MONITOR_TOKEN'] = TOKEN
                    monitor = start_process_group([str(ROOT/'monitor/build/epoll-monitor'),str(manifest),str(http_port)],
                                                  env=env,stdout=log,stderr=subprocess.STDOUT)
                    def row():
                        require(monitor.poll() is None, 'HTTP exited during test')
                        try:
                            rows = request(http_port,'workers')[1]['data']['workers']
                            return rows[0] if rows else None
                        except OSError:
                            return None
                    wait_for(row)
                received = completed = errors = 0
                with connect(port, '127.0.12.1') as client:
                    for _ in range(10):
                        send_pkg(client,0,b''); require(recv_pkg(client)==(0,b''),'normal Ping failed')
                    received += 10; completed += 10
                    if name == 'first':
                        packets = [HEADER.pack(8,0,1), HEADER.pack(9,0,0)+b'x', HEADER.pack(8,99,0), HEADER.pack(8,1,0)]
                        for packet in packets: client.sendall(packet)
                        for command in (0,5,6,7): send_pkg(client,command,b'x' if command==0 else b'')
                        received += 8; completed += 4; errors += 8
                        for length in (7,30001): client.sendall(HEADER.pack(length,0,0))
                        errors += 2
                    send_pkg(client,0,b''); require(recv_pkg(client)==(0,b''),'Ping after bad packets failed')
                    received += 1; completed += 1
                expected = {'received_total':received,'completed_total':completed,'protocol_errors_total':errors}
                current = wait_for(lambda: (s if s['request_counters']==expected else None) if (s:=snapshot()) else None)
                write(directory/'protocol-cases.json',current)
                if args.timings:
                    def timing_ready():
                        sample=snapshot()
                        return sample if sample and all(sum(sample['request_timings'][stage]['buckets'])==expected['received_total']
                            and sample['request_timings'][stage]['invalid_total']==0 for stage in ('queue_wait','processing')) else None
                    write(directory/'protocol-timings.json',wait_for(timing_ready))
                if name == 'first' and not args.tcp_only:
                    def load(index):
                        with connect(port, f'127.0.12.{index+2}') as client:
                            for _ in range(25):
                                send_pkg(client,0,b''); require(recv_pkg(client)==(0,b''),'concurrent Ping failed')
                    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                        list(pool.map(load,range(48)))
                    expected['received_total'] += 1200; expected['completed_total'] += 1200
                    current = wait_for(lambda: (s if s['request_counters']==expected else None) if (s:=snapshot()) else None)
                    write(directory/'concurrent.json',current)
                    rate = wait_for(lambda: r if (r:=row()) and r['requests']['completed_per_second'] is not None
                                    and r['requests']['completed_per_second'] > 0
                                    and r['requests']['completed_total']==expected['completed_total'] else None)
                    value = rate['requests']
                    require(abs(value['completed_per_second']-value['completed_delta']*1000/value['interval_ms'])<1e-8,'rate formula mismatch')
                    write(directory/'http-rate.json',rate)
                    observed = wait_for(lambda: r if (r:=row()) and all(r['requests'][key]==value for key,value in expected.items()) else None)
                    write(directory/'http-counts.json',observed)
                    if args.timings:
                        current=wait_for(timing_ready);write(directory/'concurrent-timings.json',current)
                        timed=wait_for(lambda: r if (r:=row()) and all(r['timings'][stage]['window_samples']==1200 for stage in ('queue_wait','processing')) else None)
                        require(all(timed['timings'][stage]['sample_count_total']==expected['received_total'] for stage in ('queue_wait','processing')), 'cumulative timing sample count mismatch')
                        write(directory/'http-timings.json',timed)
                    os.kill(workers[0],signal.SIGSTOP)
                    try:
                        paused = wait_for(lambda: r if (r:=row()) and r['status']=='stale' else None)
                        require(paused['requests']['received_total'] is None and paused['requests']['completed_per_second'] is None,'stale counters were reused')
                        if args.timings:
                            require(paused['timings']['queue_wait']['sample_count_total'] is None and paused['timings']['processing']['p95_upper_bound_us'] is None,'stale timings were reused')
                        write(directory/'http-paused.json',paused)
                    finally:
                        os.kill(workers[0],signal.SIGCONT)
                    resumed = wait_for(lambda: r if (r:=row()) and r['status']=='fresh' else None)
                    require(resumed['requests']['completed_per_second'] in (None,0),'rate baseline crossed missing samples')
                    if args.timings:
                        require(resumed['timings']['processing']['p95_upper_bound_us'] is None, 'timing percentile crossed missing samples')
                    write(directory/'http-resumed.json',resumed)
                    import asyncio
                    import httpx
                    from diagnosis.agent import Tools
                    from unittest.mock import patch
                    async def read_tool():
                        async with httpx.AsyncClient(trust_env=False) as client:
                            tools = Tools(client,None)
                            item = await tools.call('get_worker_metrics',{})
                            requests = json.loads(item['excerpt'])['response']['data']['workers'][0]['requests']
                            require(all(requests[key]==value for key,value in expected.items()),'diagnosis raw counter mismatch')
                            if args.timings:
                                timings=json.loads(item['excerpt'])['response']['data']['workers'][0]['timings']
                                require(all(timings[stage]['sample_count_total']==expected['received_total'] for stage in ('queue_wait','processing')), 'diagnosis timing count mismatch')
                            write(directory/'tool-evidence.json',item)
                    with patch.dict(os.environ,{'EPOLL_MONITOR_PORT':str(http_port),'EPOLL_MONITOR_TOKEN':TOKEN}):
                        asyncio.run(read_tool())
                    if args.hold:
                        print(f'HOLD: HTTP port {http_port}; Enter finishes, automatic after 300s',flush=True)
                        if select.select([sys.stdin],[],[],300)[0]: sys.stdin.readline()
                print(f'PASS {name}: {expected}',flush=True)
                process.send_signal(signal.SIGTERM)
                require(process.wait(timeout=30)==0,'normal TCP shutdown failed')
            finally:
                def stop_tcp():
                    if process is not None: stop_process_group(process)
                    require(all(not Path(f'/proc/{pid}').exists() for pid in workers),'owned Worker not reaped; preserve config')
                    require(closed(port),'TCP port still occupied; preserve config')
                    config.unlink(missing_ok=True)
                def stop_http():
                    if monitor is not None:
                        stop_process_group(monitor)
                        require(closed(http_port),'HTTP port still occupied')
                with ExitStack() as cleanup:
                    cleanup.callback(stop_tcp); cleanup.callback(stop_http)
        write(directory/'cleanup.json',{'confirmed':True,'master_pid':process.pid,'worker_pids':workers,'tcp_port':port,'http_port':http_port})
    require(hashlib.sha256((ROOT/'server/nginx.conf').read_bytes()).hexdigest()==original_hash,'local config changed')
    write(root/'summary.json',{'cleanup_confirmed':True,'local_config_sha256':original_hash,'tcp_only':args.tcp_only,'timings':args.timings})
    print(f'Evidence: {root}',flush=True)


if __name__ == '__main__': main()
