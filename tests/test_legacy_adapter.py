import unittest
from core.aa_comm.adapter.legacy_adapter import (
    LegacyAdapter, UnsupportedCapability, classify_action, parse_read, read_response,
)
from bridge.agd_link import Link
from test_sdk_audit_fake import link14


class AdapterTests(unittest.TestCase):
    def test_numeric_and_invalid_values(self):
        self.assertEqual(parse_read('125.5').value, 125.5)
        for value in ('', 'ERR 21', 'not numeric', 'nan', 'inf', None):
            with self.subTest(value=value):
                result = parse_read(value)
                self.assertFalse(result.success)
                self.assertIsNone(result.value)
        self.assertEqual(link14('125.5').num('APos'), 125.5)
        for value in ('ERR 21', '', 'nan'):
            with self.assertRaises(ValueError):
                link14(value).num('APos')

    def test_timeout_remains_unknown(self):
        def reader(key):
            raise TimeoutError('no reply')
        result = read_response(reader, 'APos')
        self.assertFalse(result.success)
        self.assertIsNone(result.value)
        self.assertIn('TimeoutError', result.error)

    def test_action_never_confuses_ack_with_motion_confirmation(self):
        for status, raw in ((True, 'ERR 21'), (False, 'OK')):
            result = classify_action(status, raw)
            self.assertFalse(result.success)
            self.assertFalse(result.confirmed)
        result = classify_action(True, 'OK')
        self.assertIsNone(result.success)
        self.assertIsNone(result.controller_accepted)
        self.assertFalse(result.confirmed)
        self.assertEqual(classify_action(True, 'ERR 21').error_code, '21')

    def test_unverified_operations_are_locked_without_sending(self):
        class Session:
            def send_receive(self, command):
                raise AssertionError('unverified operation must not send')
        adapter = LegacyAdapter(Session())
        for method, args in ((adapter.read, ('APos',)), (adapter.action, ('AStop',)),
                             (adapter.bulk_read, (['APos'],)), (adapter.get_io, (0, 1))):
            with self.assertRaises(UnsupportedCapability):
                method(*args)


if __name__ == '__main__':
    unittest.main()
