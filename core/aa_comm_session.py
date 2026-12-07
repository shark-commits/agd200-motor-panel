"""Serialized session lifecycle for a future AAComm 14 transport.

The transport factory is injected. Production integration must provide a transport
whose close() confirms release and retains its interprocess guard on failure.
"""
from threading import RLock


class SessionError(RuntimeError):
    pass


class AACommSession:
    def __init__(self, transport_factory):
        self._factory = transport_factory
        self._lock = RLock()
        self._transport = None
        self._state = 'closed'

    @property
    def state(self):
        with self._lock:
            return self._state

    def connect(self):
        with self._lock:
            if self._state != 'closed':
                raise SessionError('会话未处于关闭状态：' + self._state)
            transport = self._factory()
            self._transport = transport
            self._state = 'connecting'
            try:
                transport.connect()
                if transport.is_connected() is not True:
                    raise SessionError('未确认控制器连接')
            except BaseException:
                self._state = 'release_unconfirmed'
                raise
            self._state = 'connected'

    def is_connected(self):
        with self._lock:
            return self._state == 'connected' and self._transport.is_connected() is True

    def send_receive(self, command):
        with self._lock:
            if self._state != 'connected':
                raise SessionError('会话不可用：' + self._state)
            return self._transport.send_receive(command)

    def close(self):
        with self._lock:
            if self._state == 'closed':
                return True
            try:
                confirmed = self._transport.close()
            except BaseException:
                self._state = 'release_unconfirmed'
                raise
            if confirmed is not True:
                self._state = 'release_unconfirmed'
                raise SessionError('控制器会话释放未确认')
            self._transport = None
            self._state = 'closed'
            return True
