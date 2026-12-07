"""Windows machine-wide lock with persistent unconfirmed-session marker."""
import msvcrt
import os
from pathlib import Path


class OwnershipError(RuntimeError):
    pass


class ControllerOwnership:
    def __init__(self, directory=None):
        root = Path(directory) if directory is not None else Path(os.environ['ProgramData']) / 'AGD200' / 'locks'
        self.path = root / 'controller.lock'
        self._file = None

    def acquire(self):
        if self._file is not None:
            raise OwnershipError('控制器锁已由当前对象持有')
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(self.path, os.O_RDWR)
            handle = os.fdopen(descriptor, 'r+b')
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if 'handle' in locals():
                handle.close()
            raise OwnershipError('无法取得机器级控制器锁') from exc
        self._file = handle
        handle.seek(0)
        if handle.read() != b'0':
            self.release()
            raise OwnershipError('远端会话状态未知，需要先核验并显式恢复')
        self._write(b'1')

    def _write(self, value):
        self._file.seek(0)
        self._file.write(value)
        self._file.flush()
        os.fsync(self._file.fileno())

    def confirm_closed(self):
        if self._file is None:
            raise OwnershipError('未持有控制器锁')
        self._write(b'0')
        self.release()

    def release(self):
        if self._file is not None:
            handle, self._file = self._file, None
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                handle.close()
