"""Межпроцессная блокировка запуска: один активный запуск на корень drop-box."""

from __future__ import annotations

import errno
import fcntl
import os
from pathlib import Path
from typing import Optional


class RunLock:
    """Эксклюзивная неблокирующая блокировка (`flock`) на файл блокировки.

    Файл не удаляется при освобождении: `unlink` открытого lock-файла создаёт
    гонку (второй процесс успеет открыть новый файл с тем же именем, пока
    первый ещё держит блокировку на старом inode).
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: Optional[int] = None

    @property
    def locked(self) -> bool:
        return self._fd is not None

    def acquire(self) -> bool:
        """Занять блокировку без ожидания. False — уже занята другим запуском."""
        if self._fd is not None:
            return True
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                return False
            raise
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        except OSError:
            pass
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def read_pid(path: Path) -> Optional[int]:
    """PID владельца блокировки из файла (или None, если прочитать не удалось)."""
    try:
        text = path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None
