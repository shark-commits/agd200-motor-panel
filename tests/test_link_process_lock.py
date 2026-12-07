import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKER = r'''
import os, sys
sys.path.insert(0, sys.argv[1])
import bridge.agd_link as module
from core.aa_comm.process_lock import ControllerOwnership
module.ControllerOwnership = lambda: ControllerOwnership(sys.argv[2])
Link = module.Link
class FakeAPI:
    IsConnected = True
    fail = False
    def Disconnect(self):
        if self.fail:
            raise RuntimeError('injected disconnect failure')
        self.IsConnected = False
class FakeLink(Link):
    def _open(self):
        self.api = FakeAPI()
        self.connected = True
link = FakeLink()
for line in sys.stdin:
    command = line.strip()
    try:
        if command == 'open': link.open()
        elif command == 'fail': link.api.fail = True
        elif command == 'retry': link.api.fail = False; link.close()
        elif command == 'close': link.close()
        elif command == 'send': link.rd('APos')
        elif command == 'exit': break
        print('OK', flush=True)
    except Exception as exc:
        print('ERROR ' + str(exc), flush=True)
'''


class LockProcessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workers = []
        Path(self.temp.name, 'controller.lock').write_bytes(b'0')

    def tearDown(self):
        for proc in self.workers:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                stream.close()
        self.temp.cleanup()

    def worker(self):
        proc = subprocess.Popen([sys.executable, '-u', '-c', WORKER, str(ROOT), self.temp.name],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding='utf-8',
                                env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        self.workers.append(proc)
        return proc

    def send(self, proc, command):
        proc.stdin.write(command + '\n')
        proc.stdin.flush()
        reply = proc.stdout.readline().strip()
        if not reply:
            self.fail('worker exited: ' + proc.stderr.read())
        return reply

    def test_failed_close_retains_lock_until_retry(self):
        a, b = self.worker(), self.worker()
        self.assertEqual(self.send(a, 'open'), 'OK')
        self.assertTrue(self.send(b, 'open').startswith('ERROR'))
        self.assertEqual(self.send(a, 'fail'), 'OK')
        self.assertTrue(self.send(a, 'close').startswith('ERROR'))
        self.assertTrue(self.send(a, 'send').startswith('ERROR'))
        self.assertTrue(self.send(b, 'open').startswith('ERROR'))
        self.assertEqual(self.send(a, 'retry'), 'OK')
        self.assertEqual(self.send(b, 'open'), 'OK')
        self.assertEqual(self.send(b, 'close'), 'OK')

    def test_process_death_blocks_reconnection(self):
        a, b = self.worker(), self.worker()
        self.assertEqual(self.send(a, 'open'), 'OK')
        a.kill()
        a.wait(timeout=5)
        self.assertTrue(self.send(b, 'open').startswith('ERROR'))
        self.assertEqual(Path(self.temp.name, 'controller.lock').read_bytes(), b'1')

    def test_simultaneous_acquisition_has_one_winner(self):
        a, b = self.worker(), self.worker()
        for proc in (a, b):
            proc.stdin.write('open\n')
            proc.stdin.flush()
        replies = [proc.stdout.readline().strip() for proc in (a, b)]
        self.assertEqual(sum(reply == 'OK' for reply in replies), 1, replies)


if __name__ == '__main__':
    unittest.main()
