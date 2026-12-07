import threading
import time
import unittest

from core.aa_comm_session import AACommSession, SessionError


class FakeTransport:
    def __init__(self):
        self.connected = False
        self.close_ok = True
        self.active = 0
        self.overlap = False

    def connect(self):
        self.connected = True

    def is_connected(self):
        return self.connected

    def send_receive(self, command):
        self.active += 1
        self.overlap |= self.active > 1
        time.sleep(0.01)
        self.active -= 1
        return command

    def close(self):
        if self.close_ok:
            self.connected = False
        return self.close_ok


class SessionTests(unittest.TestCase):
    def test_one_connection_and_serialized_io(self):
        created = []
        def factory():
            item = FakeTransport()
            created.append(item)
            return item
        session = AACommSession(factory)
        session.connect()
        with self.assertRaises(SessionError):
            session.connect()
        threads = [threading.Thread(target=session.send_receive, args=(str(i),)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].overlap)
        self.assertTrue(session.close())

    def test_unconfirmed_close_blocks_reconnect_until_confirmed(self):
        transport = FakeTransport()
        session = AACommSession(lambda: transport)
        session.connect()
        transport.close_ok = False
        with self.assertRaises(SessionError):
            session.close()
        self.assertEqual(session.state, 'release_unconfirmed')
        with self.assertRaises(SessionError):
            session.connect()
        with self.assertRaises(SessionError):
            session.send_receive('APos')
        transport.close_ok = True
        self.assertTrue(session.close())
        session.connect()
        self.assertTrue(session.is_connected())
        session.close()

    def test_failed_connect_requires_confirmed_cleanup(self):
        class FailedTransport(FakeTransport):
            def connect(self):
                raise RuntimeError('connect failed')
        transport = FailedTransport()
        session = AACommSession(lambda: transport)
        with self.assertRaises(RuntimeError):
            session.connect()
        self.assertEqual(session.state, 'release_unconfirmed')
        self.assertTrue(session.close())


if __name__ == '__main__':
    unittest.main()
