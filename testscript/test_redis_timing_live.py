#!/usr/bin/env python3
"""Owned Redis/TCP/HTTP checks for client-call timing; existing business MySQL is read-only setup."""
import argparse
import asyncio
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
from unittest.mock import patch

import httpx
from diagnosis.agent import Tools
from process_group import start_process_group, stop_process_group
from protocol import require, send_pkg, recv_pkg
from test_http_monitor import TOKEN, free_port, identity, request, wait_for
from test_request_counters_live import closed, write
from test_shutdown import configure, connect, children

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--binary', type=Path, default=ROOT/'server/nginx')
    parser.add_argument('--stream', action='store_true', help='validate fixed-owner Ping admission timing')
    parser.add_argument('--async-ping', action='store_true', help='validate Redis timing across asynchronous Ping admission')
    args = parser.parse_args()
    args.binary = args.binary.resolve(strict=True)
    root = args.output.resolve(); root.mkdir(mode=0o700, parents=True, exist_ok=False)
    source = (ROOT/'server/nginx.conf').read_text()
    config_hash = hashlib.sha256(source.encode()).hexdigest()
    require(closed(6379), '6379 occupied; do not touch existing Redis')
    results = {}
    with ExitStack() as cleanup:
        log = cleanup.enter_context((root/'redis.log').open('wb'))
        redis = start_process_group(['redis-server','--bind','127.0.0.1','--port','6379',
            '--save','','--appendonly','no','--dir',str(root)],stdout=log,stderr=subprocess.STDOUT)
        cleanup.callback(stop_process_group,redis)
        redis_identity = identity(redis.pid)
        def redis_command(*command):
            require(redis.poll() is None and identity(redis.pid)==redis_identity, 'owned Redis identity changed')
            return subprocess.run(['redis-cli','-p','6379',*command],check=True,capture_output=True,text=True,timeout=5).stdout.strip()
        def ready():
            try:return redis_command('PING')=='PONG'
            except subprocess.CalledProcessError:return False
        wait_for(ready)
        for enabled in (True,False):
            directory=root/('enabled' if enabled else 'disabled');directory.mkdir(mode=0o700)
            port=free_port();http_port=free_port();metrics=directory/'metrics';config=directory/'nginx.conf'
            while http_port==port:http_port=free_port()
            overrides={'WorkerProcesses':1,'WorkerSnapshotEnable':1,'WorkerSnapshotDirectory':str(metrics),
                'RedisRateLimitEnable':int(enabled),'RedisRateLimitMaxRequests':100000000,'Sock_FloodAttackKickEnable':0,
                'RedisRateLimitStreamEnable':int(args.stream or args.async_ping),
                'RedisRateLimitAsyncEnable':int(args.async_ping)}
            lines=[line for line in configure(source,port).splitlines()
                   if not ((m:=re.match(r'\s*([A-Za-z0-9_]+)\s*=',line)) and m[1] in overrides)]
            config.write_text('\n'.join(lines+[f'{k} = {v}' for k,v in overrides.items()])+'\n');config.chmod(0o600)
            workers=[]
            with ExitStack() as owned:
                console=owned.enter_context((directory/'console.log').open('wb'))
                tcp=start_process_group([str(args.binary)],cwd=directory,stdout=console,stderr=subprocess.STDOUT)
                def stop_tcp():
                    stop_process_group(tcp)
                    require(all(not Path(f'/proc/{pid}').exists() for pid in workers),'Worker alive; preserve config')
                    require(closed(port),'TCP port still occupied; preserve config')
                    config.unlink()
                owned.callback(stop_tcp)
                def snapshot():
                    require(tcp.poll() is None,'owned TCP exited')
                    files=list(metrics.glob('worker-*.json'))
                    return json.loads(files[0].read_text()) if len(files)==1 else None
                initial=wait_for(snapshot,timeout=30);workers=children(tcp.pid)
                require(len(workers)==1,'expected one Worker')
                require(initial['request_timings']['redis_rate_limit']['enabled']==enabled,'snapshot enable mismatch')
                manifest=next(metrics.glob('master-*.json'))
                env={k:v for k,v in os.environ.items() if not k.startswith(('EPOLL_MONITOR_','EPOLL_DIAG_'))}
                env['EPOLL_MONITOR_TOKEN']=TOKEN
                monitor=start_process_group([str(ROOT/'monitor/build/epoll-monitor'),str(manifest),str(http_port)],
                    env=env,stdout=console,stderr=subprocess.STDOUT)
                def stop_http():
                    stop_process_group(monitor);require(closed(http_port),'HTTP port still occupied')
                owned.callback(stop_http)
                def row():
                    require(monitor.poll() is None,'owned HTTP exited')
                    try:
                        rows=request(http_port,'workers')[1]['data']['workers']
                        return rows[0] if rows else None
                    except OSError:return None
                wait_for(row)
                def samples(n):
                    return wait_for(lambda: r if (r:=row()) and r['timings']['redis_rate_limit']['sample_count_total']==n else None)
                with connect(port,'127.0.13.1') as client:
                    client.settimeout(12)
                    def ping():
                        send_pkg(client,0,b'');require(recv_pkg(client)==(0,b''),'Ping failed')
                    for _ in range(10):ping()
                    if enabled:
                        normal=samples(10);write(directory/'normal.json',normal)
                        require(redis_command('CLIENT','PAUSE','150','ALL')=='OK','Redis pause failed')
                        ping();delayed=samples(11);write(directory/'delayed.json',delayed)
                        buckets=delayed['timings']['redis_rate_limit']['buckets']
                        require(sum(buckets[14:])>=1,'controlled delay missing from >=100ms buckets')
                        stop_process_group(redis);require(closed(6379),'owned Redis not stopped')
                        ping();failed=samples(12);write(directory/'redis-unavailable.json',failed)
                        require(failed['requests']['completed_total']==12,'existing fail-open behavior changed')
                        results['enabled']={'normal_samples':10,'after_delay_samples':11,'after_error_samples':12,
                            'delayed_p95_upper_bound_us':delayed['timings']['redis_rate_limit']['p95_upper_bound_us'],
                            'invalid_total':failed['timings']['redis_rate_limit']['invalid_total']}
                    else:
                        disabled=wait_for(lambda: r if (r:=row()) and r['requests']['completed_total']==10 else None)
                        value=disabled['timings']['redis_rate_limit']
                        require(value['reason']=='disabled' and value['sample_count_total'] is None and value['p95_upper_bound_us'] is None,'disabled timing must be null')
                        write(directory/'disabled.json',disabled);results['disabled']=value
                    async def tool_read():
                        async with httpx.AsyncClient(trust_env=False) as http:
                            item=await Tools(http,None).call('get_worker_metrics',{})
                            data=json.loads(item['excerpt'])['response']['data']['workers'][0]
                            actual=data['timings']['redis_rate_limit'];expected=row()['timings']['redis_rate_limit']
                            require(all(actual[key]==expected[key] for key in ('sample_count_total','invalid_total','buckets')),'diagnosis timing mismatch')
                            write(directory/'tool.json',item)
                    with patch.dict(os.environ,{'EPOLL_MONITOR_PORT':str(http_port),'EPOLL_MONITOR_TOKEN':TOKEN}):asyncio.run(tool_read())
                tcp.send_signal(signal.SIGTERM);require(tcp.wait(timeout=30)==0,'TCP normal shutdown failed')
            write(directory/'cleanup.json',{'confirmed':True,'tcp_pid':tcp.pid,'worker_pids':workers,'tcp_port':port,'http_port':http_port})
    require(closed(6379),'Redis port still occupied')
    require(hashlib.sha256((ROOT/'server/nginx.conf').read_bytes()).hexdigest()==config_hash,'local config changed')
    write(root/'summary.json',{'results':results,'cleanup_confirmed':True,'local_config_sha256':config_hash,
        'async_ping':args.async_ping})
    print('PASS: normal, controlled Redis delay, exception/fail-open, disabled, HTTP and diagnosis; owned resources exited')


if __name__=='__main__':main()
