"""Логирование запуска: файл, консоль, манифест JSONL."""

from __future__ import annotations

import json
import os
import shlex
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from .models import Stats, disposal_note

LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40}
TOOL_OUTPUT_LIMIT = 2000


def truncate_tool_output(text: str, limit: int = TOOL_OUTPUT_LIMIT) -> str:
    """Обрезать длинный вывод утилиты: оставить начало и конец."""
    text = (text or "").rstrip()
    if len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    shown = head + tail
    return (f"{text[:head]}\n… обрезано ({len(text)} символов, показано {shown})\n"
            f"{text[-tail:]}")


class Console:
    """Вывод в консоль: INFO -> stdout, WARN/ERROR -> stderr, цвета только в TTY."""

    def __init__(self, no_color: bool = False, verbose: bool = False) -> None:
        self.use_color = (not no_color) and (not os.environ.get("NO_COLOR")) and sys.stdout.isatty()
        self.verbose = verbose
        self._lock = threading.Lock()
        self._progress = False

    def _paint(self, code: str, text: str) -> str:
        if not self.use_color:
            return text
        return f"\033[{code}m{text}\033[0m"

    def _clear_progress_locked(self) -> None:
        if self._progress and sys.stdout.isatty():
            sys.stdout.write("\r\033[2K")
            self._progress = False

    def _emit(self, stream, text: str) -> None:
        with self._lock:
            # прогресс-строка пишется в stdout; перед любым сообщением
            # (в т.ч. warn/error в stderr) её нужно стереть
            self._clear_progress_locked()
            stream.write(text + "\n")
            stream.flush()

    def info(self, msg: str) -> None:
        self._emit(sys.stdout, self._paint("0;32", msg))

    def warn(self, msg: str) -> None:
        self._emit(sys.stderr, self._paint("1;33", msg))

    def error(self, msg: str) -> None:
        self._emit(sys.stderr, self._paint("0;31", msg))

    def debug(self, msg: str) -> None:
        if self.verbose:
            self._emit(sys.stdout, msg)

    def stage(self, title: str) -> None:
        self._emit(sys.stdout, self._paint("0;35", f"━━━ {title} ━━━"))

    def stat(self, stats: Stats, label: str) -> None:
        text = (f"  {self._paint('0;32', f'+{stats.ok}')} "
                f"{self._paint('1;33', f'~{stats.skip}')} "
                f"{self._paint('0;31', f'-{stats.fail}')}  {label}")
        self._emit(sys.stdout, text)

    def progress(self, cur: int, total: int, name: str) -> None:
        if not sys.stdout.isatty():
            return
        name = name[:50]
        width = len(str(total))
        with self._lock:
            sys.stdout.write(f"\r\033[2K  [{cur:>{width}}/{total}] {name}")
            sys.stdout.flush()
            self._progress = True

    def progress_done(self) -> None:
        if not sys.stdout.isatty():
            return
        with self._lock:
            if self._progress:
                sys.stdout.write("\r\033[2K")
                sys.stdout.flush()
                self._progress = False

def _size_note(stats: Stats) -> str:
    if not (stats.bytes_before and stats.bytes_after):
        return ""
    pct = 100.0 * stats.bytes_after / stats.bytes_before
    return (f"{stats.bytes_before / 1e6:.1f} МБ -> "
            f"{stats.bytes_after / 1e6:.1f} МБ ({pct:.1f}%)")


class RunLog:
    """Лог-файл одного пайплайна (+ манифест для этапов переименования)."""

    def __init__(self, path: Path, console: Console,
                 manifest_path: Optional[Path] = None, level: str = "INFO",
                 tool_output_full: bool = False) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.console = console
        self.level = level.upper()
        self._threshold = LEVELS.get(self.level, 20)
        self.tool_output_full = tool_output_full
        self._lock = threading.Lock()
        self._fh = open(self.path, "a", encoding="utf-8")
        self.manifest_path = Path(manifest_path) if manifest_path else None
        self._mfh = (open(self.manifest_path, "a", encoding="utf-8")
                     if self.manifest_path else None)

    def _write(self, level: str, msg: str) -> None:
        if LEVELS.get(level, 20) < self._threshold:
            return
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            self._fh.write(f"[{ts}] [{level}] {msg}\n")
            self._fh.flush()

    def file_info(self, msg: str) -> None:
        """Строка только в файл лога (без консоли)."""
        self._write("INFO", msg)

    def info(self, msg: str) -> None:
        self._write("INFO", msg)
        if self._threshold <= LEVELS["INFO"]:
            self.console.info(msg)

    def warn(self, msg: str) -> None:
        self._write("WARN", msg)
        if self._threshold <= LEVELS["WARN"]:
            self.console.warn(msg)

    def error(self, msg: str) -> None:
        self._write("ERROR", msg)
        if self._threshold <= LEVELS["ERROR"]:
            self.console.error(msg)

    def debug(self, msg: str) -> None:
        self._write("DEBUG", msg)
        if self._threshold <= LEVELS["DEBUG"]:
            self.console.debug(msg)

    def stage(self, title: str) -> None:
        self._write("INFO", f"=== {title} ===")
        if self._threshold <= LEVELS["INFO"]:
            self.console.stage(title)

    def _write_force(self, level: str, msg: str) -> None:
        """Запись в файл в обход порога уровня (вывод внешних утилит)."""
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            self._fh.write(f"[{ts}] [{level}] {msg}\n")
            self._fh.flush()

    def tool(self, res) -> None:
        cmd = " ".join(shlex.quote(str(c)) for c in res.cmd)
        self._write_force("DEBUG", f"$ {cmd} (rc={res.rc}, {res.sec}s)")
        # при ошибке вывод сохраняется полностью, у успешных вызовов — обрезается
        full = self.tool_output_full or res.rc != 0
        if res.stdout and res.stdout.strip():
            body = res.stdout.rstrip()
            self._write_force("DEBUG", "stdout:\n" + (body if full else truncate_tool_output(body)))
        if res.stderr and res.stderr.strip():
            body = res.stderr.rstrip()
            self._write_force("DEBUG", "stderr:\n" + (body if full else truncate_tool_output(body)))

    def manifest(self, record: dict) -> None:
        if self._mfh is None:
            return
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            self._mfh.write(line + "\n")
            self._mfh.flush()

    def stat(self, label: str, stats: Stats) -> None:
        note = _size_note(stats)
        extra = f" bytes: {note}" if note else ""
        disposed = disposal_note(stats)
        line = f"{label}: ok={stats.ok} skip={stats.skip} fail={stats.fail}{extra}"
        if disposed:
            line += f"; исходники: {disposed}"
        self._write("INFO", line)
        if self._threshold <= LEVELS["INFO"]:
            self.console.stat(stats, label)
            if note:
                self.console.info("  размер: " + note)
            if disposed:
                self.console.info("  исходники: " + disposed)

    def progress(self, cur: int, total: int, name: str) -> None:
        self.console.progress(cur, total, name)

    def progress_done(self) -> None:
        self.console.progress_done()

    def close(self) -> None:
        with self._lock:
            try:
                self._fh.close()
            finally:
                if self._mfh is not None:
                    self._mfh.close()

