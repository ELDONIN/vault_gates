"""Контекст выполнения: отмена, лимит внешних процессов, резервирование целей."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from .errors import Interrupted
from .fsutil import path_key

DEFAULT_PROCESS_LIMIT = 4


class RunContext:
    """Состояние одного запуска (не разделяется между запусками)."""

    def __init__(self, process_limit: int = DEFAULT_PROCESS_LIMIT) -> None:
        self.cancel = threading.Event()
        self._lock = threading.Lock()
        self._limit = max(1, int(process_limit))
        self._slots = threading.BoundedSemaphore(self._limit)
        self._active: set = set()
        self._reserved: set[str] = set()
        # кэш результатов проверок в рамках одного запуска (не протекает
        # между запусками: каждый запуск получает свежий RunContext)
        self.cache: dict[str, object] = {}

    # --- отмена ---
    @property
    def cancelled(self) -> bool:
        return self.cancel.is_set()

    def reset_cancel(self) -> None:
        self.cancel.clear()

    def request_cancel(self) -> None:
        self.cancel.set()
        with self._lock:
            procs = list(self._active)
        for proc in procs:
            try:
                proc.terminate()
            except OSError:
                pass

    # --- лимит одновременно работающих внешних процессов ---
    @property
    def process_limit(self) -> int:
        return self._limit

    def set_process_limit(self, limit: int) -> None:
        value = max(1, int(limit))
        with self._lock:
            self._limit = value
            self._slots = threading.BoundedSemaphore(value)

    def acquire_slot(self) -> threading.BoundedSemaphore:
        """Занять слот процесса; возвращает семафор, который нужно освободить."""
        slots = self._slots
        while True:
            if self.cancel.is_set():
                raise Interrupted()
            if slots.acquire(timeout=0.1):
                return slots

    # --- активные процессы ---
    def register_process(self, proc) -> None:
        with self._lock:
            self._active.add(proc)

    def unregister_process(self, proc) -> None:
        with self._lock:
            self._active.discard(proc)

    # --- резервирование целевых имён ---
    def reserve_target(self, dst: Path) -> Optional[str]:
        key = path_key(dst)
        with self._lock:
            if key in self._reserved:
                return None
            self._reserved.add(key)
        return key

    def release_target(self, key: str) -> None:
        with self._lock:
            self._reserved.discard(key)


_current = RunContext()


def current() -> RunContext:
    return _current


def new_context(process_limit: int = DEFAULT_PROCESS_LIMIT) -> RunContext:
    """Создать свежий контекст и сделать его текущим (начало нового запуска)."""
    global _current
    _current = RunContext(process_limit)
    return _current


def install(ctx: RunContext) -> RunContext:
    """Сделать контекст текущим; возвращает предыдущий."""
    global _current
    previous = _current
    _current = ctx
    return previous
