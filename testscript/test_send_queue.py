"""Link the real O2 sender and connection code; wrap only synchronization counters."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]


class SendQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory=tempfile.TemporaryDirectory(prefix='epoll-send-test-');cls.addClassCleanup(cls.directory.cleanup)
        build=subprocess.run(['make','-C',str(ROOT/'server'),'OPTIMIZE=2'],capture_output=True,text=True,timeout=120)
        if build.returncode:raise RuntimeError((build.stdout+build.stderr)[-4000:])
        objects=ROOT/'server/app/link_obj-o2'
        renamed=Path(cls.directory.name)/'server_main.o'
        subprocess.run(['objcopy','--redefine-sym','main=epoll_server_main',str(objects/'nginx.o'),str(renamed)],check=True,timeout=10)
        cls.binary=Path(cls.directory.name)/'send-test'
        subprocess.run(['g++','-std=c++17','-O2','-g','-pthread','-Wno-bidi-chars','-I'+str(ROOT/'server/include'),
            str(ROOT/'testscript/test_send_queue.cxx'),str(renamed),
            *[str(p) for p in sorted(objects.glob('*.o')) if p.name!='nginx.o'],
            '-L/usr/local/lib','-lredis++','-lhiredis','-lmysqlclient','-Wl,-rpath,/usr/local/lib',
            '-Wl,--wrap=pthread_mutex_lock','-Wl,--wrap=sem_wait','-Wl,--wrap=epoll_wait','-o',str(cls.binary)],
            check=True,capture_output=True,timeout=60)

    def run_mode(self,mode):
        run=subprocess.run([str(self.binary),mode],capture_output=True,text=True,timeout=20)
        self.assertEqual(run.returncode,0,run.stderr)
    def test_empty_notifications_do_not_acquire_queue_mutex(self):self.run_mode('empty')
    def test_burst_delivery(self):self.run_mode('burst')
    def test_busy_connection_does_not_block_other_connection_handler_or_send(self):self.run_mode('independent')
    def test_active_job_recycle_and_old_epoll_event_after_reuse(self):self.run_mode('reuse')
    def test_partial_send_resumes_via_epoll(self):self.run_mode('partial')
    def test_stale_connection_message_is_dropped(self):self.run_mode('stale')

    def test_work_arriving_after_empty_wakeup_is_not_stranded(self):self.run_mode('late')
