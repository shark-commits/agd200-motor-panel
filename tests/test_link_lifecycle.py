import threading
import time
import unittest
from unittest.mock import patch

from bridge.agd_link import Link, SessionState, retry_pending_disconnects


class Guard:
    def __init__(self):
        self.closed = False
    def acquire(self):
        pass
    def confirm_closed(self):
        self.closed = True


class API:
    def __init__(self):
        self.IsConnected = True
        self.fail = False
        self.active = 0
        self.overlap = False
    def Disconnect(self):
        if self.fail:
            raise RuntimeError('disconnect failed')
        self.IsConnected = False
    def SendReceive(self, message):
        self.active += 1
        self.overlap |= self.active > 1
        time.sleep(.01)
        self.active -= 1
        return type('Reply', (), {'MsgReceived': 'ok'})()


class FakeSystem:
    class Enum:
        @staticmethod
        def Parse(*args):
            return None
    class Array:
        def __class_getitem__(cls, item):
            return list
    class Activator:
        @staticmethod
        def CreateInstance(*args):
            return object()
    Object = object
    String = str
    Int32 = int


class FakeLink(Link):
    def _open(self):
        self.api = API()
        self.connected = True
        self._System = FakeSystem
        self._MsgType = object()
        self._Msg = object()


class LinkLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.guard = Guard()
        self.patch = patch('bridge.agd_link.ControllerOwnership', return_value=self.guard)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_context_failure_retains_retry_and_unknown_state(self):
        link = FakeLink()
        with self.assertRaisesRegex(ValueError, 'body') as raised:
            with link:
                link.api.fail = True
                raise ValueError('body')
        self.assertTrue(any('关闭' in note or '清理' in note for note in raised.exception.__notes__))
        self.assertEqual(link.state, SessionState.DISCONNECT_UNKNOWN)
        self.assertIsNone(link.is_connected)
        self.assertFalse(self.guard.closed)
        with self.assertRaises(RuntimeError):
            link.rd('APos')
        with self.assertRaises(RuntimeError):
            link.open()
        link.api.fail = False
        self.assertEqual(retry_pending_disconnects(), [])
        self.assertEqual(link.state, SessionState.DISCONNECTED)
        self.assertTrue(self.guard.closed)

    def test_normal_context_closes(self):
        link = FakeLink()
        with link:
            self.assertTrue(link.is_connected)
        self.assertEqual(link.state, SessionState.DISCONNECTED)
        self.assertTrue(self.guard.closed)

    def test_send_receive_serialized(self):
        link = FakeLink()
        with link:
            api = link.api
            threads = [threading.Thread(target=link.rd, args=('APos',)) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertFalse(api.overlap)


if __name__ == '__main__':
    unittest.main()
