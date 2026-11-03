"""Exercise real hiredis I/O and admission queue against an owned controllable RESP peer."""
from contextlib import contextmanager
from pathlib import Path
import json
import select
import socket
import subprocess
import tempfile
import threading
import time
import unittest

ROOT=Path(__file__).resolve().parents[1]


class RedisStreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory=tempfile.TemporaryDirectory(prefix='epoll-pipeline-test-')
        cls.addClassCleanup(cls.directory.cleanup);cls.binary=Path(cls.directory.name)/'pipeline'
        subprocess.run(['g++','-std=c++17','-O2','-g','-pthread','-Wall','-Wextra','-Werror',
            '-I'+str(ROOT/'server/include'),str(ROOT/'testscript/test_redis_stream.cxx'),
            str(ROOT/'server/logic/ngx_redis_stream.cxx'),'-L/usr/local/lib','-lhiredis',
            '-Wl,-rpath,/usr/local/lib','-o',str(cls.binary)],check=True,capture_output=True,timeout=30)

    @contextmanager
    def peer(self, mode):
        listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen();listener.settimeout(.1)
        self.first_received=threading.Event()
        self.release_replies=threading.Event()
        held=mode in ('async_lifetime','async_overload','async_stop')
        mode=mode.removeprefix('async_')
        port=listener.getsockname()[1];stop=threading.Event();commands=[];connections=[];failures=[]
        def serve():
            attempts=0;loads=0;key_attempts={}
            while not stop.is_set():
                try:client,_=listener.accept()
                except socket.timeout:continue
                except OSError:return
                connections.append(client);client.settimeout(.5)
                try:
                    with client.makefile('rb') as reader:
                        while not stop.is_set():
                            line=reader.readline()
                            if not line:break
                            if not line.startswith(b'*'):raise ValueError('invalid request array')
                            parts=[]
                            for _ in range(int(line[1:])):
                                length=int(reader.readline()[1:]);value=reader.read(length)
                                if reader.read(2)!=b'\r\n':raise ValueError('invalid bulk terminator')
                                parts.append(value)
                            commands.append(parts)
                            if parts[:2]==[b'SCRIPT',b'LOAD']:
                                loads+=1;client.sendall(b'$40\r\n'+b'a'*40+b'\r\n');continue
                            if parts[0]!=b'EVALSHA':raise ValueError('unexpected command')
                            if held and not self.first_received.is_set():
                                self.first_received.set()
                                if not self.release_replies.wait(5):raise TimeoutError('reply gate not released')
                                if stop.is_set():break
                            if mode=='continuous':
                                if parts[3]==b'key:0':self.first_received.set()
                                elif parts[3]==b'key:1':client.sendall(b':100\r\n')
                                elif parts[3]==b'key:2':client.sendall(b':101\r\n:102\r\n')
                                else:raise ValueError('unexpected continuity key')
                                continue
                            attempts+=1
                            key=parts[3];key_attempts[key]=key_attempts.get(key,0)+1
                            if mode=='deadline':time.sleep(.15);continue
                            if mode=='stop':time.sleep(.2);continue
                            if mode=='partial' and attempts==3:client.close();break
                            if attempts==1 and mode in ('overload','normal','partial'):time.sleep(.08)
                            if mode=='twice_missing' or (mode=='missing' and loads==0) or (
                                    mode=='mixed' and int(key.split(b':')[1])%2==0 and key_attempts[key]==1):
                                result=b'-NOSCRIPT No matching script\r\n'
                            elif mode=='wrongtype' or (mode=='mixed_error' and int(key.split(b':')[1])%4==0):result=b'-WRONGTYPE incompatible key\r\n'
                            else:result=b':'+str(int(parts[3].split(b':')[1])+100).encode()+b'\r\n'
                            if mode=='fragmented':
                                for byte in result:client.sendall(bytes([byte]))
                            else:client.sendall(result)
                except (OSError,TimeoutError):pass
                except Exception as error:failures.append(error)
                finally:client.close()
        thread=threading.Thread(target=serve);thread.start()
        try:yield port,commands
        finally:
            stop.set();self.release_replies.set();listener.close()
            for client in connections:
                try:client.shutdown(socket.SHUT_RDWR)
                except OSError:pass
                client.close()
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive(),'owned RESP peer did not stop')
            self.assertFalse(failures,failures)

    def run_mode(self, mode):
        with self.peer(mode) as (port,commands):
            run=subprocess.run([str(self.binary),str(port),mode],capture_output=True,text=True,timeout=8)
            self.assertEqual(run.returncode,0,run.stderr)
            data=json.loads(run.stdout)
        return data,commands

    def test_concurrent_results_stay_with_their_keys(self):
        data,commands=self.run_mode('normal');self.assertEqual(data['ok'],48)
        self.assertEqual(len(commands),48)

    def test_fragmented_replies(self):self.run_mode('fragmented')

    def test_no_script_loads_once_and_retries_only_once(self):
        data,commands=self.run_mode('missing');self.assertEqual(data['ok'],1)
        self.assertEqual([c[0] for c in commands],[b'EVALSHA',b'SCRIPT',b'EVALSHA'])
        _,commands=self.run_mode('twice_missing')
        self.assertEqual([c[0] for c in commands],[b'EVALSHA',b'SCRIPT',b'EVALSHA'])

    def test_non_noscript_error_not_retried(self):
        _,commands=self.run_mode('wrongtype');self.assertEqual(len(commands),1)

    def test_mixed_noscript_retries_only_missing_keys(self):
        data,commands=self.run_mode('mixed');self.assertEqual(data['ok'],48)
        keys=[c[3] for c in commands if c[0]==b'EVALSHA']
        for i in range(48):self.assertEqual(keys.count(f'key:{i}'.encode()),2 if i%2==0 else 1)

    def test_one_command_error_does_not_fail_other_results(self):
        data,commands=self.run_mode('mixed_error');self.assertEqual(data['errors'],12)
        self.assertEqual(len(commands),48)

    def test_overflow_rejected_before_backend(self):
        data,commands=self.run_mode('overload')
        self.assertGreater(data['overloaded'],0);self.assertEqual(len(commands),data['ok'])

    def test_deadline_removes_queued_requests_and_resets_owner(self):
        data,commands=self.run_mode('deadline')
        self.assertEqual(data['errors'],48);self.assertLess(len(commands),48)

    def test_partial_success_is_not_replayed_after_disconnect(self):
        data,commands=self.run_mode('partial')
        keys=[c[3] for c in commands if c[0]==b'EVALSHA']
        self.assertEqual(len(keys),len(set(keys)))
        self.assertGreater(data['ok'],0);self.assertGreater(data['errors'],0)

    def test_first_result_and_new_command_progress_before_tail_reply(self):
        with self.peer('continuous') as (port,commands):
            process=subprocess.Popen([str(self.binary),str(port),'continuous'],stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                self.assertTrue(self.first_received.wait(2),'first command did not reach peer')
                process.stdin.write('go\n');process.stdin.flush()
                stdout,stderr=process.communicate(timeout=5)
                self.assertEqual(process.returncode,0,stderr)
                self.assertTrue(json.loads(stdout)['continuous'])
            finally:
                if process.poll() is None:process.kill();process.wait(timeout=5)
            self.assertEqual([c[3] for c in commands],[b'key:0',b'key:1',b'key:2'])

    def test_stop_cancels_waiters_and_joins_owner(self):
        data,_=self.run_mode('stop');self.assertGreater(data['errors'],0)

    def run_gated(self, mode):
        with self.peer(mode) as (port,commands):
            process=subprocess.Popen([str(self.binary),str(port),mode],stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                self.assertTrue(select.select([process.stdout],[],[],3)[0],
                    'Submit did not return while the peer withheld replies')
                self.assertEqual(process.stdout.readline().strip(),'submitted')
                self.assertTrue(self.first_received.wait(2),'command did not reach peer')
                if mode!='async_stop':self.release_replies.set()
                process.stdin.write('go\n');process.stdin.flush()
                stdout,stderr=process.communicate(timeout=5)
                self.assertEqual(process.returncode,0,stderr)
                data=json.loads(stdout)
            finally:
                if process.poll() is None:process.kill();process.wait(timeout=5)
        return data,commands

    def test_submit_returns_before_reply_and_owns_key_and_capture(self):
        data,commands=self.run_gated('async_lifetime')
        self.assertEqual(data['ok'],48);self.assertEqual(data['released'],49)
        self.assertEqual(sorted(c[3] for c in commands),sorted(f'key:{i}'.encode() for i in range(48)))

    def test_async_capacity_rejection_releases_capture_without_callback(self):
        data,commands=self.run_gated('async_overload')
        self.assertEqual(data['overloaded'],46);self.assertEqual(len(commands),2)

    def test_async_stop_cancels_once_and_releases_all_captures(self):
        data,_=self.run_gated('async_stop')
        self.assertEqual(data['errors'],48);self.assertEqual(data['callbacks'],48)

    def test_async_deadline_releases_incoming_waiting_and_inflight_requests(self):
        data,commands=self.run_mode('async_deadline')
        self.assertEqual(data['errors'],48);self.assertLess(len(commands),48)
        self.assertLess(data['elapsed_ms'],1000)

    def test_async_partial_success_not_replayed(self):
        data,commands=self.run_mode('async_partial')
        keys=[c[3] for c in commands if c[0]==b'EVALSHA']
        self.assertEqual(len(keys),len(set(keys)))
        self.assertGreater(data['ok'],0);self.assertGreater(data['errors'],0)

    def test_async_noscript_only_retries_missing_requests(self):
        data,commands=self.run_mode('async_mixed');self.assertEqual(data['ok'],48)
        keys=[c[3] for c in commands if c[0]==b'EVALSHA']
        for i in range(48):self.assertEqual(keys.count(f'key:{i}'.encode()),2 if i%2==0 else 1)

    def test_async_one_error_does_not_fail_other_requests(self):
        data,commands=self.run_mode('async_mixed_error')
        self.assertEqual(data['errors'],12);self.assertEqual(len(commands),48)

    def test_completion_can_submit_without_holding_stream_mutex(self):
        data,commands=self.run_mode('async_chain')
        self.assertEqual(data['ok'],2);self.assertEqual([c[3] for c in commands],[b'key:0',b'key:1'])

    def test_callback_exception_is_contained_and_not_retried(self):
        data,commands=self.run_mode('async_throw')
        self.assertEqual(data['ok'],48);self.assertEqual(len(commands),48)

    def test_count_and_submit_share_one_owner_and_match_results(self):
        data,commands=self.run_mode('async_coexist')
        self.assertEqual(data['ok'],48);self.assertEqual(len(commands),49)

    def test_stop_racing_with_submit_releases_accepted_and_rejected_captures(self):
        data,_=self.run_mode('async_race')
        self.assertEqual(data['ok']+data['errors']+data['overloaded'],48)
