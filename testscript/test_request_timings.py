import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

class RequestTimingTests(unittest.TestCase):
    def test_original_pool_shutdown_still_drains_jobs(self):
        with tempfile.TemporaryDirectory(prefix='epoll-timing-shutdown-') as folder:
            binary=str(Path(folder)/'shutdown')
            subprocess.run(['g++','-std=c++17','-pthread','-I'+str(ROOT/'server/include'),
                            str(ROOT/'testscript/test_threadpool_shutdown.cxx'),str(ROOT/'server/misc/ngx_c_memory.cxx'),
                            '-o',binary],check=True,timeout=30,capture_output=True)
            subprocess.run([binary],check=True,timeout=15)

    def test_real_pool_distinguishes_queue_wait_and_processing(self):
        with tempfile.TemporaryDirectory(prefix='epoll-request-timing-') as folder:
            binary = str(Path(folder)/'timings')
            subprocess.run(['g++','-std=c++17','-pthread','-Wall','-Wextra','-Werror',
                            '-Wno-bidi-chars','-Wno-unused-variable','-I'+str(ROOT/'server/include'),
                            str(ROOT/'testscript/test_request_timings.cxx'),str(ROOT/'server/misc/ngx_c_memory.cxx'),
                            '-o',binary],check=True,timeout=30)
            results={}
            for mode,args in [('queued',[]),('processing',['processing'])]:
                run=subprocess.run([binary,*args],check=True,capture_output=True,text=True,timeout=20)
                results[mode]=json.loads(run.stdout)
            if os.getenv('EPOLL_TIMING_EVIDENCE'):
                path=Path(os.environ['EPOLL_TIMING_EVIDENCE']);path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(json.dumps(results,indent=2)+'\n')
