"""Offline observations of 12.1.1 wrapper and 14.0 Link contracts.

These fakes demonstrate current Python behavior, not controller equivalence.
"""
import importlib.util
from pathlib import Path
import unittest

from bridge.agd_link import Link, SessionState

LEGACY_PATH = Path(__file__).resolve().parents[2] / 'api_bridge' / 'agito_bridge.py'


class FakeSystem:
    class Enum:
        @staticmethod
        def Parse(*args): return None
    class Array:
        def __class_getitem__(cls, item): return list
    class Activator:
        @staticmethod
        def CreateInstance(*args): return object()
    Object = object
    String = str
    Int32 = int


class Fake14:
    def __init__(self, text): self.text = text
    def SendReceive(self, message):
        return type('Event', (), {'MsgReceived': self.text})()


class Fake12:
    def __init__(self, result): self.result = result
    def SendCommandString(self, controller, command): return self.result
    def SendBulkCommandString(self, controller, command): return self.result


def link14(text):
    link = Link()
    link._System = FakeSystem
    link._MsgType = link._Msg = object()
    link.api = Fake14(text)
    link.connected = True
    link.state = SessionState.CONNECTED
    return link


class FakeContractAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not LEGACY_PATH.is_file():
            raise unittest.SkipTest('12.1.1 wrapper is outside this checkout')
        spec = importlib.util.spec_from_file_location('audit_legacy_bridge', LEGACY_PATH)
        cls.legacy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.legacy)

    def test_integer_response_matches_only_after_explicit_conversion(self):
        old = self.legacy.read_value(Fake12((True, ' 42 ')), object(), 'APos')
        new = link14(' 42 ').rd('APos')
        self.assertEqual(old['value'], 42)
        self.assertEqual(int(new.strip()), old['value'])

    def test_error_response_is_not_automatically_a_14_exception(self):
        old = self.legacy.read_value(Fake12((False, 'ERR 21')), object(), 'APos')
        self.assertFalse(old['ok'])
        self.assertIsNone(old['value'])
        self.assertEqual(link14('ERR 21').rd('APos'), 'ERR 21')

    def test_num_default_can_mask_error(self):
        self.assertEqual(link14('ERR 21').num('APos'), 0)

    def test_legacy_bulk_rejects_wrong_count_or_error(self):
        for response in ('1>ERR 21', '1', '1>2>3'):
            self.assertIsNone(self.legacy.bulk_read(Fake12((True, response)), object(), ['A', 'B']))
        self.assertEqual(self.legacy.bulk_read(Fake12((True, '1>2')), object(), ['A', 'B']), [1, 2])

    def test_legacy_action_reports_transport_flag_separately_from_text(self):
        self.assertEqual(self.legacy.action(Fake12((True, 'ERR 21')), object(), 'AStop'), (True, 'ERR 21'))
        self.assertEqual(link14('ERR 21').action('AStop'), 'ERR 21')


if __name__ == '__main__':
    unittest.main()
