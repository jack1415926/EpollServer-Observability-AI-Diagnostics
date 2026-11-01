"""Exercise the real Make rules: flags, isolated artifacts and rebuild after config changes."""
import os
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]


class OptimizationBuildTests(unittest.TestCase):
    def test_o0_o2_outputs_are_isolated_and_configuration_changes_rebuild(self):
        with tempfile.TemporaryDirectory(prefix='epoll-build-flags-') as directory:
            root=Path(directory);(root/'app').mkdir();(root/'src').mkdir();(root/'helper').mkdir()
            (root/'helper/z.cxx').write_text('void helper() {}\n')
            shutil.copy2(ROOT/'server/common.mk',root/'common.mk')
            (root/'config.mk').write_text('# fixture build configuration\n')
            (root/'src/main.cxx').write_text('''#include <cstdio>
int main() {
#ifdef __OPTIMIZE__
std::puts("optimized");
#else
std::puts("unoptimized");
#endif
}
''')
            (root/'src/makefile').write_text('BIN = nginx\ninclude '+str(root/'common.mk')+'\n')
            def build(level, force=False):
                subprocess.run(['make','-f',str(root/'common.mk'),f'BUILD_ROOT={root}',
                    'DEBUG=true',f'OPTIMIZE={level}'],cwd=root/'helper',check=True,capture_output=True,timeout=30)
                return subprocess.run(['make','-f',str(root/'src/makefile'),f'BUILD_ROOT={root}',
                    'DEBUG=true',f'OPTIMIZE={level}',*(['-B'] if force else [])],cwd=root/'src',check=True,capture_output=True,text=True,timeout=30)
            build(0);o0=root/'nginx';stamp=(root/'app/link_obj/main.o').stat().st_mtime_ns
            self.assertEqual(subprocess.check_output([o0],text=True).strip(),'unoptimized')
            build(2);self.assertEqual(subprocess.check_output([root/'nginx-o2'],text=True).strip(),'optimized')
            self.assertEqual((root/'app/link_obj/main.o').stat().st_mtime_ns,stamp)
            self.assertTrue((root/'app/link_obj-o2/main.o').exists())
            digest=hashlib.sha256((root/'nginx-o2').read_bytes()).hexdigest()
            build(2,force=True)
            self.assertEqual(hashlib.sha256((root/'nginx-o2').read_bytes()).hexdigest(),digest,
                             'first link and relink must use the same object order')
            subprocess.run(['make','-f',str(root/'common.mk'),f'BUILD_ROOT={root}',
                'DEBUG=true','OPTIMIZE=2'],cwd=root/'src',check=True,capture_output=True,timeout=30)
            self.assertFalse((root/'-o2').exists(), 'object-only directories must not link a program')
            build(0);self.assertEqual((root/'app/link_obj/main.o').stat().st_mtime_ns,stamp)
            # Make configuration is an actual prerequisite, not a flag value hidden from Make.
            old=(root/'config.mk').stat().st_mtime_ns
            os.utime(root/'config.mk',ns=(old+2_000_000_000,old+2_000_000_000))
            self.assertIn(' -c ',build(0).stdout)
