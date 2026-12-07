"""AGD200 直连通道（AAComm 14.0，PCSuite 同款）。

通过本机 AACommServer，以 ConnectionData 连接控制器 172.1.1.101:50000。
与 upl_build 共用同一套程序集加载，保证编译/下载/读写是一条通道。

用法：
    from agd_link import Link
    with Link() as L:
        print(L.rd("APos"))
        L.wr("AMotorOn=1")
"""
import os
import sys
import time
from enum import Enum
from functools import wraps
from threading import RLock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.aa_comm.process_lock import ControllerOwnership

DEFAULT_IP = "172.1.1.101"
DEFAULT_PORT = 50000
CTRL_ID = 5          # ProductTypes.AGD200_AGC300_ID

# Keep uncertain sessions alive even if a with-statement or caller drops Link.
_PENDING_CLOSE = set()


def retry_pending_disconnects():
    """Retry uncertain cleanup retained after a Link was lost by its caller."""
    errors = []
    for link in tuple(_PENDING_CLOSE):
        try:
            link.close()
        except Exception as exc:
            errors.append(str(exc))
    return errors


class SessionState(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTING = "disconnecting"
    DISCONNECT_UNKNOWN = "disconnect_unknown"


def _serialized(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._io_lock:
            return method(self, *args, **kwargs)
    return wrapped


class Link:
    """控制器直连会话。with 退出时自动断开。"""

    def __init__(self, ip=DEFAULT_IP, port=DEFAULT_PORT, ctrl_id=CTRL_ID):
        self.ip = ip
        self.port = port
        self.ctrl_id = ctrl_id
        self.api = None
        self.connected = False
        self._guard = None
        self._disconnect_unknown = False
        self._io_lock = RLock()
        self.state = SessionState.DISCONNECTED

    @property
    def is_connected(self):
        with self._io_lock:
            if self.state == SessionState.DISCONNECT_UNKNOWN:
                return None
            return self.state == SessionState.CONNECTED

    # ---------- 生命周期 ----------

    @_serialized
    def open(self):
        if self._guard is not None:
            raise RuntimeError("此 Link 已持有控制器会话")
        guard = ControllerOwnership()
        guard.acquire()
        self._guard = guard
        self.state = SessionState.CONNECTING
        try:
            self._open()
        except BaseException as exc:
            try:
                self.close()
            except Exception as close_error:
                exc.add_note("连接清理失败：%s" % close_error)
            raise
        self.state = SessionState.CONNECTED
        return self

    def _open(self):
        import upl_build as _build
        if not _build.ensure_server():
            raise RuntimeError("PCSuite AACommServer 未能启动（本机 TCP 399）")
        System, loaded = _build.bootstrap()
        self._System = System
        self._loaded = loaded
        AA = loaded["AAComm"]
        self._AA = AA

        BF = System.Reflection.BindingFlags
        self._ALL = (BF.Public | BF.NonPublic | BF.Instance
                     | BF.Static | BF.DeclaredOnly)

        CD = AA.GetType("AAComm.Services.ConnectionData")
        CT = AA.GetType("AAComm.Shared.ChannelType")
        api_type = AA.GetType("AAComm.CommAPI")

        cd = System.Activator.CreateInstance(CD)
        cd.CommChannelType = System.Enum.Parse(CT, "Ethernet")
        a, b, c, d = [int(x) for x in self.ip.split(".")]
        cd.ET_IP_A, cd.ET_IP_B, cd.ET_IP_C, cd.ET_IP_D = a, b, c, d
        cd.ET_Port = System.Int32(self.port)
        cd.ControllerType = System.Int32(self.ctrl_id)

        # 仅在本机服务未就绪时重试。每次先清理旧 API，再创建新 API。
        for attempt in range(3):
            api = System.Activator.CreateInstance(api_type)
            self.api = api
            self.connect_result = api.Connect(cd, False)
            self.connect_result_name = str(self.connect_result)
            self.connected = bool(api.IsConnected)
            if self.connected:
                break
            if "NotRunning" not in self.connect_result_name or attempt == 2:
                break
            self._disconnect()
            time.sleep(0.5)
            if not _build.ensure_server():
                break
        if not self.connected:
            raise RuntimeError("控制器连接失败：%s (IsConnected=%s)"
                               % (self.connect_result_name, self.connected))

        # 用户单位未初始化时，参数名解析会返回 ERR 4020
        try:
            api.RefreshUserUnits()
        except Exception:
            pass

        self._MsgType = AA.GetType("AAComm.Shared.MessageType")
        self._Msg = AA.GetType("AAComm.Services.AACommMessage")

    def _disconnect(self):
        api = self.api
        self.connected = False
        self.state = SessionState.DISCONNECTING
        if api is None:
            return
        try:
            result = api.Disconnect()
            if result is False:
                raise RuntimeError("Disconnect 返回失败")
            if api.IsConnected:
                raise RuntimeError("Disconnect 后 IsConnected 仍为 True")
        except BaseException:
            self._disconnect_unknown = True
            self.state = SessionState.DISCONNECT_UNKNOWN
            _PENDING_CLOSE.add(self)
            raise
        self.api = None
        self._disconnect_unknown = False

    @_serialized
    def close(self):
        # Do not release the OS lock until the existing API confirms disconnect.
        self._disconnect()
        guard = self._guard
        if guard is not None:
            try:
                guard.confirm_closed()
            except BaseException:
                self.state = SessionState.DISCONNECT_UNKNOWN
                _PENDING_CLOSE.add(self)
                raise
            self._guard = None
        self.state = SessionState.DISCONNECTED
        _PENDING_CLOSE.discard(self)

    def __enter__(self):
        return self.open()

    def __exit__(self, exc_type, exc, tb):
        try:
            self.close()
        except Exception as close_error:
            if exc is None:
                raise
            exc.add_note("连接清理失败：%s" % close_error)
        return False

    # ---------- 收发 ----------

    @_serialized
    def _send(self, text, timeout_ms=3000, msg_type="Regular"):
        if self.state != SessionState.CONNECTED or not self.connected:
            raise RuntimeError("控制器会话未打开或状态未知")
        mt = self._System.Enum.Parse(self._MsgType, msg_type)
        args = self._System.Array[self._System.Object]([
            self._System.String(text), mt, self._System.Int32(timeout_ms)])
        msg = self._System.Activator.CreateInstance(self._Msg, args)
        evt = self.api.SendReceive(msg)
        return str(evt.MsgReceived)

    def rd(self, key):
        """读参数，返回字符串原值。"""
        return self._send(key)

    def num(self, key):
        """Return a finite number, or raise when the response cannot be parsed."""
        from core.aa_comm.adapter.legacy_adapter import parse_read
        result = parse_read(self.rd(key))
        if not result.success:
            raise ValueError(result.error + ': ' + result.raw_response)
        return result.value

    def wr(self, command):
        """写参数或发命令，返回回复文本。"""
        return self._send(command)

    def action(self, command):
        return self.wr(command)


if __name__ == "__main__":
    with Link() as L:
        for k in ("APos", "AMotorOn", "AMotionMode", "AProgStat[1]",
                  "AProgError[1]", "AAInPort[1]", "AGenData[8]",
                  "AGenData[10]", "AGenData[17]"):
            try:
                print("%-16s %s" % (k, L.rd(k)))
            except Exception as exc:
                print("%-16s 读取失败 %s" % (k, exc))
