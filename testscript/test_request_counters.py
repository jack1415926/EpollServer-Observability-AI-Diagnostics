from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class RequestCountersTests(unittest.TestCase):
    def test_disabled_and_concurrent_relaxed_counters(self):
        with tempfile.TemporaryDirectory(prefix='epoll-request-counter-unit-') as folder:
            binary = str(Path(folder)/'counter')
            subprocess.run(['g++','-std=c++17','-pthread','-Wall','-Wextra','-Werror',
                            '-I'+str(ROOT/'server/include'),str(ROOT/'testscript/test_request_counters.cxx'),
                            '-o',binary], check=True,timeout=30)
            subprocess.run([binary],check=True,timeout=5)
