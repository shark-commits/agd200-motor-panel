import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from core.aa_comm.process_lock import ControllerOwnership, OwnershipError

ROOT = Path(__file__).resolve().parents[1]
WORKER = """
import sys
from core.aa_comm.process_lock import ControllerOwnership
lock = ControllerOwnership(sys.argv[1])
try:
    lock.acquire()
    print('ACQUIRED', flush=True)
    command = sys.stdin.readline().strip()
    if command == 'close':
        lock.confirm_closed()
except Exception as exc:
    print('DENIED ' + str(exc), flush=True)
"""

class OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        Path(self.tmp.name, 'controller.lock').write_bytes(b'0')
        self.processes = []
        self.installs = []
        for name in ('install_a', 'install_b'):
            dest = Path(self.tmp.name, name)
            (dest / 'core' / 'aa_comm').mkdir(parents=True)
            shutil.copy2(ROOT / 'core' / 'aa_comm' / 'process_lock.py', dest / 'core' / 'aa_comm')
            self.installs.append(dest)

    def tearDown(self):
        for p in self.processes:
            if p.poll() is None:
                p.kill()
            p.wait()
            for stream in (p.stdin, p.stdout, p.stderr):
                stream.close()
        self.tmp.cleanup()

    def worker(self, install=0):
        env = {**os.environ, 'PYTHONPATH': str(self.installs[install]), 'PYTHONIOENCODING': 'utf-8'}
        p = subprocess.Popen([sys.executable, '-u', '-c', WORKER, self.tmp.name], cwd=self.installs[install],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding='utf-8', env=env)
        self.processes.append(p)
        return p

    def test_different_working_directories_and_clean_close(self):
        a, b = self.worker(0), self.worker(1)
        self.assertEqual(a.stdout.readline().strip(), 'ACQUIRED')
        self.assertTrue(b.stdout.readline().startswith('DENIED'))
        a.stdin.write('close\n'); a.stdin.flush(); a.wait(timeout=5)
        c = self.worker(1)
        self.assertEqual(c.stdout.readline().strip(), 'ACQUIRED')
        c.stdin.write('close\n'); c.stdin.flush(); c.wait(timeout=5)

    def test_crash_blocks_reconnect_despite_os_lock_release(self):
        a = self.worker()
        self.assertEqual(a.stdout.readline().strip(), 'ACQUIRED')
        a.kill(); a.wait(timeout=5)
        b = self.worker(1)
        self.assertTrue(b.stdout.readline().startswith('DENIED'))
        self.assertEqual(Path(self.tmp.name, 'controller.lock').read_bytes(), b'1')

    def test_lock_permission_failure_is_denied(self):
        lock = ControllerOwnership(self.tmp.name)
        with patch('core.aa_comm.process_lock.os.open', side_effect=PermissionError('denied')):
            with self.assertRaises(OwnershipError):
                lock.acquire()
        self.assertIsNone(lock._file)

    def test_missing_and_corrupt_marker_are_denied(self):
        path = Path(self.tmp.name, 'controller.lock')
        path.unlink()
        with self.assertRaises(OwnershipError):
            ControllerOwnership(self.tmp.name).acquire()
        path.write_bytes(b'0corrupt')
        with self.assertRaises(OwnershipError):
            ControllerOwnership(self.tmp.name).acquire()

    def test_unknown_initial_state_fails_closed(self):
        Path(self.tmp.name, 'controller.lock').write_bytes(b'')
        p = self.worker()
        self.assertTrue(p.stdout.readline().startswith('DENIED'))

if __name__ == '__main__':
    unittest.main()
