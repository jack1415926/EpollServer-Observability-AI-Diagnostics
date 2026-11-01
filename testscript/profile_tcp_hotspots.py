#!/usr/bin/env python3
"""One bounded O2/Redis-off diagnostic load; external GDB and /proc sampling only."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import queue
import signal
import socket
import subprocess
import sys
import threading
import time

from benchmark_monitor_overhead import configure,free_tcp_port,closed,validate_allocation
from performance_sampler import parse_status
from process_group import start_process_group,stop_process_group
from protocol import require,send_pkg,recv_pkg
from test_http_monitor import identity,wait_for

ROOT=Path(__file__).resolve().parents[1]


def write(path,value):path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


class Debugger:
    def __init__(self,binary,directory,log,stacks):
        self.messages=queue.Queue();self.token=0;self.stopped=threading.Event()
        env={**os.environ,'DEBUGINFOD_URLS':'','EPOLL_HOTSPOT_STACKS':str(stacks)}
        self.process=start_process_group(['gdb','-q','--nx','--interpreter=mi2','-iex','set debuginfod enabled off',
            '--args','taskset','-c','0-3',str(binary)],cwd=directory,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,text=True,bufsize=1,env=env)
        def read():
            for line in self.process.stdout:
                log.write(line);log.flush()
                if line.startswith('*stopped'):self.stopped.set()
                self.messages.put(line.rstrip())
        self.reader=threading.Thread(target=read,daemon=True);self.reader.start()
        try:
            for command in ('-gdb-set mi-async on','-gdb-set detach-on-fork off','-gdb-set schedule-multiple on',
                            '-gdb-set follow-fork-mode parent','-gdb-set confirm off','-gdb-set print frame-arguments none'):
                self.command(command)
            for sig in ('SIGTERM','SIGCHLD','SIGPIPE'):
                self.console(f'handle {sig} nostop noprint pass')
            self.command('-exec-run')
        except BaseException:
            self.close();raise

    def command(self,command,timeout=15):
        self.token+=1;token=str(self.token)
        self.process.stdin.write(token+command+'\n');self.process.stdin.flush()
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            line=self.messages.get(timeout=max(.01,deadline-time.monotonic()))
            if line.startswith(token+'^'):
                require(not line.startswith(token+'^error'),line)
                return line
        raise TimeoutError(command)

    def console(self,command):return self.command('-interpreter-exec console '+json.dumps(command))

    def snapshot(self):
        begin=time.clock_gettime(time.CLOCK_BOOTTIME);self.stopped.clear()
        self.command('-exec-interrupt --all');require(self.stopped.wait(10),'debugger did not stop')
        try:self.console('source '+str(ROOT/'testscript/gdb_hotspot_snapshot.py'))
        finally:self.command('-exec-continue --all')
        return {'begin':begin,'end':time.clock_gettime(time.CLOCK_BOOTTIME)}

    def close(self):
        if self.process.poll() is None:
            try:self.command('-gdb-exit');self.process.wait(timeout=10)
            finally:stop_process_group(self.process)
        self.reader.join(timeout=2)


def thread_observation(pid,tid):
    root=Path(f'/proc/{pid}/task/{tid}')
    values=(root/'stat').read_text().rsplit(')',1)[1].split()
    status=parse_status((root/'status').read_text())
    row={'pid':pid,'tid':tid,'state':values[0],'user_ticks':int(values[11]),'system_ticks':int(values[12]),
         'voluntary':status['main_thread_voluntary_context_switches'],
         'involuntary':status['main_thread_nonvoluntary_context_switches'],'futex_wait':None}
    syscall=(root/'syscall').read_text().split()
    if syscall and syscall[0]=='202' and len(syscall)>2 and int(syscall[2],16)&127 in (0,9):row['futex_wait']=syscall[1]
    return row


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--preflight',action='store_true')
    args=parser.parse_args();root=args.output.resolve();root.mkdir(mode=0o700,parents=True,exist_ok=False)
    os.sched_setaffinity(0,range(4,12))
    binary=ROOT/'server/nginx-o2';config=ROOT/'server/nginx.conf';before=sha(binary);config_hash=sha(config)
    port=free_tcp_port();private=root/'nginx.conf';private.write_text(configure(config.read_text(),port,'snapshot',False));private.chmod(0o600)
    write(root/'manifest.json',{'binary_sha256':before,'local_config_sha256':config_hash,'tcp_port':port,
        'git_commit':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        'preflight':args.preflight,'perf_available':False,'method':'external GDB snapshots plus per-thread /proc counters; not a throughput benchmark'})
    identities=[];pause=threading.Event();stop=threading.Event();observations=[];errors=[];pauses=[];load=None;debugger=None
    def sample():
        while not stop.is_set():
            if not pause.is_set():
                try:
                    began=time.clock_gettime(time.CLOCK_BOOTTIME);rows=[]
                    for worker in context['workers']:
                        require(identity(worker['pid'])==worker['start_ticks'],'Worker identity changed')
                        for task in Path(f"/proc/{worker['pid']}/task").iterdir():
                            rows.append(thread_observation(worker['pid'],int(task.name)))
                    observations.append({'began_boottime_sec':began,'boottime_sec':time.clock_gettime(time.CLOCK_BOOTTIME),'threads':rows})
                except (OSError,ValueError) as exc:errors.append(type(exc).__name__+':'+str(exc));stop.set()
            stop.wait(.25)
    with (root/'gdb.log').open('w') as log:
        try:
            debugger=Debugger(binary,root,log,root/'stacks.jsonl')
            def ready():
                require(debugger.process.poll() is None,'debugger exited during startup')
                files=list((root/'metrics').glob('master-*.json'))
                if len(files)!=1:return None
                master=json.loads(files[0].read_text())
                return master if len(master['workers'])==4 and len(list((root/'metrics').glob('worker-*.json')))==4 else None
            master=wait_for(ready,timeout=40)
            context={'tcp_port':port,'master_pid':master['master_pid'],'master_start_ticks':master['master_start_ticks'],
                'workers':[{'pid':w['pid'],'start_ticks':w['process_start_ticks']} for w in master['workers']]}
            identities=[(context['master_pid'],context['master_start_ticks'])]+[(w['pid'],w['start_ticks']) for w in context['workers']]
            write(root/'context.json',context)
            if args.preflight:
                with socket.create_connection(('127.0.0.1',port),timeout=10) as client:
                    for _ in range(10):send_pkg(client,0,b'');require(recv_pkg(client)==(0,b''),'preflight Ping failed')
                observations.append({'boottime_sec':time.clock_gettime(time.CLOCK_BOOTTIME),
                    'threads':[thread_observation(w['pid'],w['pid']) for w in context['workers']]})
                pauses.append(debugger.snapshot())
                data=json.loads((root/'stacks.jsonl').read_text().splitlines()[0])
                require(len(data['inferiors'])==5 and all(i.get('locking_model')=='per_connection' or i['locks']['io'] for i in data['inferiors']),'debug symbols/locks unavailable')
            else:
                thread=threading.Thread(target=sample);thread.start()
                command=['taskset','-c','4-11',sys.executable,str(ROOT/'testscript/tcp_stress_test.py'),
                    '--port',str(port),'--timeout','15','--concurrency','200','--processes','6','--requests-per-client','10000',
                    '--source-ip','127.0.3.1','--receive-mode','into','--validation-mode','strict','--socket-mode','kernel-timeout',
                    '--latency-mode','sampled','--latency-sample-every','100','--build-mode','debug','--server-workers','4',
                    '--worker-threads','120','--rate-limit-mode','disabled','--balance-context',str(root/'context.json'),
                    '--balance-tolerance-percent','2','--warmup-per-client','500','--json-out',str(root/'load.json')]
                with (root/'load.log').open('wb') as output:
                    load=start_process_group(command,stdout=output,stderr=subprocess.STDOUT)
                    deadline=time.monotonic()+120;next_snapshot=time.monotonic()+5
                    while load.poll() is None:
                        require(time.monotonic()<deadline,'bounded load exceeded 120s')
                        require(not errors,'thread observation failed: '+str(errors[:1]))
                        if time.monotonic()>=next_snapshot and len(pauses)<8:
                            pause.set()
                            try:pauses.append(debugger.snapshot())
                            finally:pause.clear()
                            next_snapshot=time.monotonic()+3
                        stop.wait(.1)
                    require(load.returncode==0,'diagnostic load failed')
                raw=json.loads((root/'load.json').read_text())
                require(raw['result']['successful']==2000000 and raw['result']['failed']==raw['result']['not_attempted']==0,'request failures')
                validate_allocation(raw['allocation'],context,10000,500,2)
                write(root/'workload-result.json',raw['result'])
            stop.set()
            if 'thread' in locals():thread.join(timeout=5)
            debugger.stopped.clear()
            os.kill(context['master_pid'],signal.SIGTERM)
            def exited():
                for pid,start in identities:
                    try:
                        if identity(pid)==start:
                            if debugger.stopped.is_set():
                                debugger.stopped.clear();debugger.console('inferior 1')
                                debugger.command('-exec-continue --all')
                            return False
                    except FileNotFoundError:pass
                return True
            wait_for(exited,timeout=20)
        finally:
            stop.set()
            if 'thread' in locals():thread.join(timeout=5)
            if load is not None:stop_process_group(load,timeout=2)
            if debugger is not None:debugger.close()
            write(root/'observations.json',{'samples':observations,'errors':errors,'debugger_pauses':pauses,'clock_ticks':os.sysconf('SC_CLK_TCK')})
            for pid,start in identities:
                try:require(identity(pid)!=start,'owned process remains; preserve config')
                except FileNotFoundError:pass
            require(closed(port),'owned TCP port remains; preserve config')
            private.unlink()
    require(sha(binary)==before and sha(config)==config_hash,'binary/local config changed')
    write(root/'cleanup.json',{'confirmed':True,'identities':identities,'tcp_port':port,'private_config_removed':True})
    print('PASS: bounded diagnostic run and owned resource cleanup; evidence:',root)


if __name__=='__main__':main()
