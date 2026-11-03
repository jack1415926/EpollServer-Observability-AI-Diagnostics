"""Temporary sampling diagnostic; reuse real workload, DB preflight and cleanup from the standard runner."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'testscript'))
import benchmark_monitor_overhead as bench
from process_group import start_process_group
from protocol import require
from test_http_monitor import identity,wait_for
from test_stage3_live import TestDatabase

BASE=Path(__file__).resolve().parent
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--preflight',action='store_true');args=parser.parse_args()
    root=BASE/('profile-preflight' if args.preflight else 'profile-measured');root.mkdir(mode=0o700)
    require(bench.closed(6379),'6379 occupied; protect original Redis')
    before=json.loads((BASE/'before.json').read_text());binary=BASE/'binaries/nginx-o2'
    require(bench.sha(binary)==before['binary_sha256'] and bench.sha(ROOT/'server/nginx.conf')==before['config_sha256'],'frozen input changed')
    original_start=bench.start_process_group
    def instrument(command,**kwargs):
        if str(binary) in command:
            kwargs['env']={**os.environ,'LD_PRELOAD':str(BASE/'pool_profile.so'),
                'EPOLL_POOL_PROFILE_PREFIX':str(Path(kwargs['cwd'])/'pool-profile')}
        return original_start(command,**kwargs)
    bench.start_process_group=instrument
    with ExitStack() as cleanup:
        output=cleanup.enter_context((root/'redis.log').open('wb'))
        redis=start_process_group(['redis-server','--bind','127.0.0.1','--port','6379','--save','',
            '--appendonly','no','--daemonize','no','--dir',str(root)],stdout=output,stderr=subprocess.STDOUT)
        cleanup.callback(bench.stop_owned,redis,[6379])
        def ready():
            require(redis.poll() is None,'private Redis exited')
            return subprocess.run(['redis-cli','PING'],capture_output=True,timeout=3).stdout.strip()==b'PONG'
        wait_for(ready)
        database=TestDatabase(root/'database');environment=database.__enter__()
        cleanup.callback(database.__exit__,None,None,None)
        environment={k:v for k,v in environment.items() if not k.startswith(('EPOLL_DIAG','EPOLL_MONITOR_EVENT_',
            'EPOLL_MONITOR_RECEIVE_','EPOLL_MONITOR_SEND_'))}
        subprocess.run(database.admin,input="GRANT SELECT,INSERT,UPDATE ON epoll_monitor_test.monitor_event TO 'monitor_test'@'127.0.0.1';",
            text=True,capture_output=True,check=True,timeout=10)
        bench.write(root/'owned-services.json',{'redis_pid':redis.pid,'redis_start_ticks':identity(redis.pid),'redis_port':6379,
            'mysql_pid':database.process.pid,'mysql_start_ticks':identity(database.process.pid),
            'mysql_port':environment['EPOLL_MONITOR_DB_PORT'],'mysql_data_root':str(database.root)})
        run_args=argparse.Namespace(binary=binary,monitor=ROOT/'monitor/build/epoll-monitor',
            report=ROOT/'artifacts/stage3-live-dvpeok8b/experiments/round-1-experiment.json',
            worker_threads=120,optimization='sampled_pool10',redis_limit_comparison=True,
            smoke=args.preflight,balanced=True,balance_tolerance_percent=2,explore=None)
        run=bench.run_round(run_args,root,1,'full',environment,database,True)
    context=json.loads((root/run['directory']/'context.json').read_text())
    records=[json.loads((root/run['directory']/f'pool-profile-{w["pid"]}.json').read_text()) for w in context['workers']]
    for record in records:
        require(record['fetch']['samples']>0 and record['fetch_errors']==0 and
            record['fetch']['samples']==record['held']['samples']==record['release']['samples'], 'profile boundary missing/mismatched')
    require(sum(r['waited_samples'] for r in records)>0,'condition wait was not intercepted')
    require(bench.closed(6379) and not database.root.exists(),'private resources not cleaned')
    bench.write(root/'summary.json',{'scope':'sampling_diagnostic_not_performance_comparison','run':run,
        'sample_every':64,'sample_scope':'Worker lifetime: startup + same-connection warmup + measurement',
        'records':records,'cleanup_confirmed':True,'original_binary_config_unchanged':
        bench.sha(binary)==before['binary_sha256'] and bench.sha(ROOT/'server/nginx.conf')==before['config_sha256']})
    print('PASS sampled fetch/condition-wait/held/release boundaries and cleanup:',root,flush=True)

if __name__=='__main__':main()
