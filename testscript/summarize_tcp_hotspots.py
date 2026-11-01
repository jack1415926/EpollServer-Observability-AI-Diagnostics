#!/usr/bin/env python3
"""Summarize external thread counters and stacks; not a perf cycle profile."""
import argparse
import collections
import json
from pathlib import Path


def role(pid,tid,frames):
    if pid==tid:return 'io_loop'
    text=' '.join(frames)
    for needle,name in [('CThreadPool::ThreadFunc','business'),('ServerSendQueueThread','send'),
                        ('CWorkerSnapshot::Run','snapshot'),('ServerRecyConnectionThread','recycle'),
                        ('ServerTimerQueueMonitorThread','timer')]:
        if needle in text:return name
    return 'unknown'


def lock_kind(address,locks):
    if address is None:return None
    value=int(address,16)
    for name,pointer in locks.items():
        if pointer and value==int(pointer,16):return 'idle_condition' if name.startswith('idle_condition') else 'connection_io' if name.startswith('connection_io@') else name
    return 'other_futex'


def overlap(begin,end,pauses):return any(begin<p['end'] and end>p['begin'] for p in pauses)


def summarize(root):
    context=json.loads((root/'context.json').read_text());workers={w['pid'] for w in context['workers']}
    raw=json.loads((root/'load.json').read_text());allocation=raw['allocation']
    begin=allocation['measurement_started_boottime_sec'];end=allocation['measurement_finished_boottime_sec']
    counters=json.loads((root/'observations.json').read_text());pauses=counters['debugger_pauses'];hz=counters['clock_ticks']
    roles={};locks={};stack_sites=collections.Counter();stack_waits=collections.Counter();snapshot_count=0
    for line in (root/'stacks.jsonl').read_text().splitlines():
        sample=json.loads(line)
        if not begin<=sample['boottime_sec']<=end:continue
        snapshot_count+=1
        for process in sample['inferiors']:
            pid=process['pid']
            if pid not in workers:continue
            locks.setdefault(pid,{}).update(process['locks'])
            for thread in process['threads']:
                tid=thread['tid'];name=role(pid,tid,thread['frames'])
                if name!='unknown' or (pid,tid) not in roles:roles[pid,tid]=name
                kind=lock_kind(thread.get('futex_wait'),process['locks'])
                if kind:stack_waits[kind]+=1
                if kind in ('io','connection_io'):
                    text=' '.join(thread['frames'])
                    site=next((s for s in ('CSocekt::msgSend','CLogicSocket::threadRecvProcFunc',
                        'CSocekt::ngx_epoll_process_events','CSocekt::ServerSendQueueThread') if s in text),'other')
                    stack_sites[site]+=1
    cpu=collections.defaultdict(lambda:{'user_ticks':0,'system_ticks':0,'voluntary':0,'involuntary':0})
    top=collections.Counter();waits=collections.Counter();states=collections.Counter();observed=0;wall=0
    selected=[s for s in counters['samples'] if s.get('began_boottime_sec',s['boottime_sec'])>=begin and s['boottime_sec']<=end
              and not overlap(s.get('began_boottime_sec',s['boottime_sec']),s['boottime_sec'],pauses)]
    for sample in selected:
        observed+=1
        for thread in sample['threads']:
            key=thread['pid'],thread['tid'];name=roles.get(key,'unknown');states[name+':'+thread['state']]+=1
            kind=lock_kind(thread['futex_wait'],locks.get(thread['pid'],{}))
            if kind:waits[name+':'+kind]+=1
    for previous,current in zip(selected,selected[1:]):
        if overlap(previous['boottime_sec'],current['boottime_sec'],pauses):continue
        before={(t['pid'],t['tid']):t for t in previous['threads']}
        wall+=current['boottime_sec']-previous['boottime_sec']
        for thread in current['threads']:
            key=thread['pid'],thread['tid']
            if key not in before:continue
            name=roles.get(key,'unknown');deltas={field:thread[field]-before[key][field] for field in cpu[name]}
            if any(v<0 for v in deltas.values()):continue
            for field,value in deltas.items():cpu[name][field]+=value
            top[key]+=deltas['user_ticks']+deltas['system_ticks']
    for item in cpu.values():
        item['cpu_seconds']=(item['user_ticks']+item['system_ticks'])/hz
        item['cpu_percent']=item['cpu_seconds']/wall*100 if wall else None
        item['system_cpu_share_percent']=item['system_ticks']/(item['user_ticks']+item['system_ticks'])*100 if item['user_ticks']+item['system_ticks'] else None
    return {'workload_result':raw['result'],'thread_cpu_roles':dict(cpu),'observed_nonpause_seconds':wall,
        'debugger_pause_seconds':sum(p['end']-p['begin'] for p in pauses),'stack_snapshots_inside_measurement':snapshot_count,
        'proc_samples_inside_measurement':observed,'sampled_futex_waits':dict(waits),'sampled_thread_states':dict(states),
        'stack_futex_waits':dict(stack_waits),'io_wait_stack_sites':dict(stack_sites),
        'top_threads':[{'pid':key[0],'tid':key[1],'role':roles.get(key,'unknown'),'cpu_ticks':ticks} for key,ticks in top.most_common(12)],
        'mean_business_io_waiters':(waits['business:io']+waits['business:connection_io'])/observed if observed else None,
        'roles_mapped':dict(collections.Counter(roles.values())),
        'limits':['External GDB all-stop pauses perturb scheduling; result QPS is diagnostic only.',
                  'CPU percentages are /proc thread counter deltas outside debugger pauses, not perf function-cycle percentages.',
                  'Futex counts are observed waiting residency samples, not lock acquisition counts or exact wait durations.',
                  'Normal receive-condition idle waits are counted separately from mutex contention.']}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('directory',type=Path);args=parser.parse_args()
    result=summarize(args.directory);(args.directory/'analysis.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
