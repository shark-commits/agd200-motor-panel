"""Conservative result parsing and locked compatibility surface."""
import math
import re

from .result_types import ActionResult, ReadResult


_ERR = re.compile(r'^\s*ERR(?:\s+([+-]?\d+))?(?:\s|$)', re.IGNORECASE)


def parse_read(response):
    if not isinstance(response, str):
        return ReadResult(False, None, '', '响应不是文本')
    raw = response
    text = raw.strip()
    if not text or _ERR.match(text):
        return ReadResult(False, None, raw, '控制器返回空值或错误')
    try:
        value = float(text)
    except ValueError:
        return ReadResult(False, None, raw, '响应不是有效数字')
    if not math.isfinite(value):
        return ReadResult(False, None, raw, '数值不是有限值')
    return ReadResult(True, value, raw, None)


def read_response(reader, key):
    """Convert a reader's response or exception to a result without guessing a value."""
    try:
        return parse_read(reader(key))
    except Exception as exc:
        return ReadResult(False, None, '', '%s: %s' % (type(exc).__name__, exc))


def classify_action(transport_success, response):
    raw = response if isinstance(response, str) else ''
    match = _ERR.match(raw)
    if transport_success is False or match:
        return ActionResult(False, raw, match.group(1) if match else None, False,
                            transport_success, False if match else None)
    # No documented controller ACK mapping or physical feedback exists yet.
    return ActionResult(None, raw, None, False, transport_success, None)


class UnsupportedCapability(RuntimeError):
    pass


class LegacyAdapter:
    """All device operations remain unavailable until their semantics are verified."""
    def __init__(self, session):
        self.session = session

    def read(self, key):
        raise UnsupportedCapability('单值读取的 14.0 设备语义尚未验证')

    def action(self, command):
        raise UnsupportedCapability('动作响应与设备行为尚未验证')

    def bulk_read(self, keys):
        raise UnsupportedCapability('批量读取尚未验证')

    def get_io(self, axis, channel):
        raise UnsupportedCapability('模拟输入映射尚未验证')
