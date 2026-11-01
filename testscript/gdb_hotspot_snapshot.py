"""Run inside GDB; record names/addresses only, never function arguments."""
import gdb
import json
import os
import time

result={'boottime_sec':time.clock_gettime(time.CLOCK_BOOTTIME),'inferiors':[]}
for inferior in gdb.inferiors():
    if not inferior.pid:continue
    threads=inferior.threads()
    if not threads:continue
    threads[0].switch()
    item={'pid':inferior.pid,'locks':{},'threads':[]}
    expressions={'io':'&g_socket.m_ioMutex','send_queue':'&g_socket.m_sendMessageQueueMutex',
                 'receive_queue':'&CThreadPool::m_pthreadMutex',
                 'idle_condition_0':'&CThreadPool::m_pthreadCond.__data.__g_signals[0]',
                 'idle_condition_1':'&CThreadPool::m_pthreadCond.__data.__g_signals[1]'}
    for name,expression in expressions.items():
        try:item['locks'][name]=hex(int(gdb.parse_and_eval(expression)))
        except gdb.error:item['locks'][name]=None
    for thread in threads:
        thread.switch();frames=[];futex_wait=None
        try:
            frame=gdb.newest_frame()
            try:
                if int(frame.read_register('orig_rax'))==202 and int(frame.read_register('rsi'))&127 in (0,9):
                    futex_wait=hex(int(frame.read_register('rdi')))
            except (gdb.error,ValueError):pass
            while frame and len(frames)<14:
                frames.append(frame.name() or hex(int(frame.pc())));frame=frame.older()
        except gdb.error:pass
        item['threads'].append({'tid':thread.ptid[1],'frames':frames,'futex_wait':futex_wait})
    result['inferiors'].append(item)
with open(os.environ['EPOLL_HOTSPOT_STACKS'],'a') as stream:stream.write(json.dumps(result)+'\n')
