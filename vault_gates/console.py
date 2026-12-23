"""Вывод в консоль: INFO/DEBUG -> stdout, WARN/ERROR -> stderr, цвета только в TTY."""

from __future__ import annotations

import os
import shutil
import sys
import threading
from typing import Callable, Optional

from .models import PipelineSummary, Stats, disposal_note
from .report import format_stage_table, format_summary, size_note


class Console:
    """Вывод в консоль: INFO -> stdout, WARN/ERROR -> stderr, цвета только в TTY."""

    def __init__(self, no_color: bool = False, verbose: bool = False,
                 quiet: bool = False, table_style: str = "auto") -> None:
        self._is_tty = sys.stdout.isatty()
        self.use_color = (not no_color) and (not os.environ.get("NO_COLOR")) and self._is_tty
        self.verbose = verbose
        self.quiet = quiet
        self.style = self._resolve_style(table_style)
        self.table_mode = self.style != "plain"
        self._lock = threading.Lock()
        self._progress = False

    def _resolve_style(self, table_style: str) -> str:
        """Стиль таблиц: auto -> рамки только в UTF-8 терминале, иначе plain."""
        style = (table_style or "auto").lower()
        if style in ("box", "light", "ascii", "plain"):
            return style
        if not self._is_tty:
            return "plain"
        encoding = (getattr(sys.stdout, "encoding", "") or "").lower()
        return "box" if "utf" in encoding else "ascii"

    def _paint(self, code: str, text: str) -> str:
        if not self.use_color:
            return text
        return f"\033[{code}m{text}\033[0m"

    @staticmethod
    def _term_width() -> int:
        try:
            return max(40, shutil.get_terminal_size((80, 24)).columns)
        except OSError:  # pragma: no cover - защита от нестандартного окружения
            return 80

    @staticmethod
    def _indent_continuation(text: str, prefix: str = "    │ ") -> str:
        """Продолжения многострочного сообщения — с отступом, чтобы не рвать вывод."""
        lines = text.splitlines() or [""]
        if len(lines) == 1:
            return lines[0]
        tail = [f"{prefix}{line}" if line else prefix.rstrip() for line in lines[1:]]
        return "\n".join([lines[0], *tail])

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
        if self.quiet:
            return
        self._emit(sys.stdout, msg)

    def warn(self, msg: str) -> None:
        badge = self._paint("1;33", "⚠") if self.use_color else "предупреждение:"
        self._emit(sys.stderr, self._indent_continuation(f"{badge} {msg}"))

    def error(self, msg: str) -> None:
        badge = self._paint("0;31", "✗") if self.use_color else "ошибка:"
        self._emit(sys.stderr, self._indent_continuation(f"{badge} {msg}"))

    def debug(self, msg: str) -> None:
        if self.verbose and not self.quiet:
            self._emit(sys.stdout, msg)

    def _title_painter(self) -> Optional[Callable[[str], str]]:
        """Фиолетовый только для текста заголовка таблицы (рамки не красятся)."""
        if not self.use_color:
            return None
        return lambda text: self._paint("1;35", text)

    def stat(self, stats: Stats, label: str, sec: Optional[float] = None) -> None:
        if self.quiet or self.table_mode:
            return
        if self.use_color:
            counts = (f"{self._paint('0;32', f'✓ {stats.ok}')}  "
                      f"{self._paint('1;33', f'↷ {stats.skip}')}  "
                      f"{self._paint('0;31', f'✗ {stats.fail}')}")
        else:
            counts = f"ok={stats.ok} skip={stats.skip} fail={stats.fail}"
        time_note = f"   {sec:.1f} с" if sec is not None else ""
        self._emit(sys.stdout, f"  {label}  {counts}{time_note}")

    def pipeline_table(self, summary: PipelineSummary) -> None:
        """Таблица этапов пайплайна (только в табличном режиме)."""
        if self.quiet or not self.table_mode:
            return
        lines = format_stage_table(summary, style=self.style,
                                   max_width=self._term_width(),
                                   title_painter=self._title_painter())
        self._emit(sys.stdout, "")  # пустая строка перед таблицей
        for line in lines:
            self._emit(sys.stdout, line)
        note = size_note(summary.stats)
        if note:
            self.info("  размер: " + note)
        disposed = disposal_note(summary.stats)
        if disposed:
            self.info("  исходники: " + disposed)

    def summary(self, rows: list[PipelineSummary], total_sec: float) -> None:
        """Итоговая таблица по пайплайнам и этапам."""
        if self.quiet:
            return
        lines = format_summary(rows, total_sec, style=self.style,
                               max_width=self._term_width(),
                               title_painter=self._title_painter())
        self._emit(sys.stdout, "")  # пустая строка перед таблицей
        for line in lines:
            self._emit(sys.stdout, line)

    def progress(self, cur: int, total: int, name: str) -> None:
        if self.quiet or not sys.stdout.isatty():
            return
        pct = int(100 * cur / total) if total else 100
        counter = f"[{cur:>{len(str(total))}}/{total} {pct:>3}%] "
        avail = max(10, self._term_width() - len(counter) - 3)
        if len(name) > avail:
            head = (avail - 1) // 2
            tail = avail - 1 - head
            name = f"{name[:head]}…{name[-tail:]}" if tail > 0 else f"{name[:avail - 1]}…"
        with self._lock:
            sys.stdout.write(f"\r\033[2K  {counter}{name}")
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

