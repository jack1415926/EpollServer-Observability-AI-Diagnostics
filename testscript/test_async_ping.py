"""Real single-worker pool + logic + hiredis; only the Redis RESP peer is controlled."""
from contextlib import contextmanager
import json
from pathlib import Path
import select
import socket
import subprocess
import tempfile
import threading
import unittest

ROOT=Path(__file__).resolve().parents[1]


class AsyncPingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory=tempfile.TemporaryDirectory(prefix='epoll-async-ping-')
        cls.addClassCleanup(cls.directory.cleanup)
        cls.binary=Path(cls.directory.name)/'async-ping'
        run=subprocess.run(['make','-C',str(ROOT/'server'),'OPTIMIZE=2'],capture_output=True,text=True,timeout=120)
        if run.returncode:raise RuntimeError((run.stdout+run.stderr)[-4000:])
        objects=ROOT/'server/app/link_obj-o2'
        renamed=Path(cls.directory.name)/'main.o'
        subprocess.run(['objcopy','--redefine-sym','main=epoll_server_main',str(objects/'nginx.o'),str(renamed)],check=True,timeout=10)
        run=subprocess.run(['g++','-std=c++17','-O2','-g','-pthread','-Wno-bidi-chars','-I'+str(ROOT/'server/include'),
            str(ROOT/'testscript/test_async_ping.cxx'),str(renamed),
            *[str(p) for p in sorted(objects.glob('*.o')) if p.name!='nginx.o'],
            '-L/usr/local/lib','-lredis++','-lhiredis','-lmysqlclient','-Wl,-rpath,/usr/local/lib',
            '-Wl,--wrap=_ZN7CMemory10FreeMemoryEPv','-Wl,--wrap=_ZN7CMemory11AllocMemoryEib',
            '-o',str(cls.binary)],capture_output=True,text=True,timeout=60)
        if run.returncode:raise RuntimeError(run.stderr)

    @contextmanager
    def peer(self,mode):
        listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen();listener.settimeout(.1)
        stop=threading.Event();release=threading.Event();first=threading.Event()
        clients=[];commands=[];failures=[]
        def serve():
            while not stop.is_set():
                try:client,_=listener.accept()
                except socket.timeout:continue
                except OSError:return
                clients.append(client);client.settimeout(.5)
                try:
                    with client.makefile('rb') as reader:
                        while not stop.is_set():
                            line=reader.readline()
                            if not line:break
                            assert line.startswith(b'*'),line
                            parts=[]
                            for _ in range(int(line[1:])):
                                length=int(reader.readline()[1:]);parts.append(reader.read(length))
                                assert reader.read(2)==b'\r\n'
                            assert parts[0]==b'EVALSHA' and parts[3]==b'RateLimit:127.0.0.1',parts
                            commands.append(parts);first.set()
                            if mode=='partial_delivery' and len(commands)<8:continue
                            if not release.wait(6):raise TimeoutError('test did not release replies')
                            if stop.is_set():break
                            client.sendall(b'-ERR controlled backend error\r\n' if mode=='error' else
                                           b':1\r\n' * (8 if mode=='partial_delivery' else 1))
                except OSError:pass
                except Exception as error:failures.append(repr(error))
                finally:client.close()
        thread=threading.Thread(target=serve);thread.start()
        try:yield listener.getsockname()[1],first,release,commands
        finally:
            stop.set();release.set();listener.close()
            for client in clients:
                try:client.shutdown(socket.SHUT_RDWR)
                except OSError:pass
                client.close()
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive(),'owned RESP peer did not exit')
            self.assertFalse(failures,failures)

    def run_mode(self,mode):
        result=self.run_implementation(mode,'callback')
        for implementation in ('event_callback','event_batch'):
            with self.subTest(implementation=implementation):
                self.assertEqual(self.run_implementation(mode,implementation)['completed'],result['completed'])
        return result

    def run_implementation(self,mode,implementation):
        with self.peer(mode) as (port,first,release,commands):
            process=subprocess.Popen([str(self.binary),str(port),mode,implementation],stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                self.assertTrue(select.select([process.stdout],[],[],4)[0],'worker did not reach sentinel')
                self.assertEqual(process.stdout.readline().strip(),'submitted')
                if mode!='race':self.assertTrue(first.wait(2),'Redis command missing')
                process.stdin.write('go\n');process.stdin.flush()
                if mode in ('budget','delivery_full','partial_delivery','queued_cancel'):
                    self.assertTrue(select.select([process.stdout],[],[],2)[0],'worker did not block')
                    self.assertEqual(process.stdout.readline().strip(),'blocked')
                if mode not in ('cancel','deadline','race'):release.set()
                stdout,stderr=process.communicate(timeout=7)
                self.assertEqual(process.returncode,0,stderr)
                result=json.loads(stdout)
                if mode in ('cancel','deadline','race'):
                    if mode!='race':self.assertGreaterEqual(len(commands),1)
                    self.assertLessEqual(len(commands),result['redis_commands'])
                else:self.assertEqual(len(commands),result['redis_commands'])
                self.assertTrue(result['buffers_released_once']);self.assertEqual(result['pending'],0)
            finally:
                if process.poll() is None:process.kill();process.wait(timeout=5)
        return result

    def test_cancel_preflight_releases_messages_and_connection_tokens(self):
        self.assertEqual(self.run_mode('cancel')['completed'],0)

    def test_single_worker_returns_before_redis_and_resumes_without_double_count(self):
        self.assertEqual(self.run_mode('normal')['completed'],8)

    def test_continuation_waiting_keeps_shared_capacity_permits(self):
        result=self.run_mode('budget')
        self.assertEqual(result['completed'],128);self.assertEqual(result['redis_commands'],128)

    def test_redis_stream_rejection_is_counted_separately(self):
        self.assertEqual(self.run_mode('stream_full')['completed'],8)

    def test_full_continuation_queue_drops_and_releases_without_business(self):
        self.assertEqual(self.run_mode('delivery_full')['completed'],0)

    def test_partial_continuation_batch_keeps_only_the_jobs_that_fit(self):
        self.assertEqual(self.run_mode('partial_delivery')['completed'],3)

    def test_disconnect_blocks_recycle_until_cancel_and_reused_connection_works(self):
        self.assertEqual(self.run_mode('reuse')['completed'],1)

    def test_backend_error_fails_open_only_on_business_worker(self):
        self.assertEqual(self.run_mode('error')['completed'],8)

    def test_limit_result_rejects_before_handler(self):
        self.assertEqual(self.run_mode('limited')['completed'],0)

    def test_deadline_completes_once_and_releases_tokens(self):
        self.assertEqual(self.run_mode('deadline')['completed'],8)

    def test_shutdown_cancels_already_queued_continuations(self):
        self.assertEqual(self.run_mode('queued_cancel')['completed'],0)

    def test_shutdown_racing_initial_submissions_releases_all_messages(self):
        self.assertEqual(self.run_mode('race')['completed'],0)
