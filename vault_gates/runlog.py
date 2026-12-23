"""Лог-файл одного пайплайна: запись, манифест, обрезка по лимиту размера."""

from __future__ import annotations

import json
import re
import shlex
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, Optional, Protocol

from . import __version__
from .console import Console
from .models import Options, StageSummary, Stats, disposal_note
from .report import format_options, format_size, size_note

if TYPE_CHECKING:  # pragma: no cover - только для проверки типов
    from .tools import ToolResult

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


def _legacy_log_re(prefixes: Iterable[str]) -> Optional[re.Pattern]:
    """Шаблон устаревших пофайловых логов `<пайплайн>_YYYYmmdd_HHMMSS[_N].(log|jsonl)`."""
    names = sorted({p for p in prefixes if p}, key=len, reverse=True)
    if not names:
        return None
    return re.compile(
        r"^(?:" + "|".join(re.escape(p) for p in names) +
        r")_\d{8}_\d{6}(?:_\d+)?\.(?:log|jsonl)$")


def cleanup_legacy_logs(log_dir: Path, prefixes: Iterable[str]) -> list[Path]:
    """Удалить устаревшие пофайловые логи старых запусков.

    Затрагиваются только файлы вида `<пайплайн>_YYYYmmdd_HHMMSS[_N].log|.jsonl`
    для известных пайплайнов; посторонние файлы и симлинки не трогаются.
    """
    pattern = _legacy_log_re(prefixes)
    removed: list[Path] = []
    if pattern is None:
        return removed
    try:
        entries = list(Path(log_dir).iterdir())
    except OSError:
        return removed
    for path in entries:
        if path.is_symlink() or pattern.match(path.name) is None:
            continue
        try:
            if path.is_file():
                path.unlink()
                removed.append(path)
        except OSError:
            continue
    return removed


def _line_cut(data: bytes, start: int, *, record_start: bool) -> int:
    """Смещение начала строки не раньше start (чтобы не разрезать запись).

    При record_start=True (текстовый лог) дополнительно пропускаются
    продолжения многострочных записей (строки с отступом 4 пробела) и пустые
    строки, чтобы первая оставленная строка начиналась с `[дата] [уровень]`.
    """
    if start <= 0:
        return 0
    nl = data.find(b"\n", start)
    if nl < 0:
        return len(data)
    pos = nl + 1
    if record_start:
        while pos < len(data):
            if not (data.startswith(b"    ", pos) or data.startswith(b"\n", pos)):
                break
            nxt = data.find(b"\n", pos)
            if nxt < 0:
                return len(data)
            pos = nxt + 1
    return pos


class LogSink(Protocol):
    """Минимальный интерфейс лога, нужный этапам конвертации и раннеру."""

    def info(self, msg: str, kind: str = "log", **fields) -> None: ...

    def warn(self, msg: str, kind: str = "log", **fields) -> None: ...

    def error(self, msg: str, kind: str = "log", **fields) -> None: ...

    def debug(self, msg: str) -> None: ...

    def file_info(self, msg: str, **fields) -> None: ...

    def file_stat(self, label: str, stats: Stats) -> None: ...

    def stat(self, label: str, stats: Stats) -> None: ...

    def stage(self, title: str) -> None: ...

    def manifest(self, record: dict) -> None: ...

    def tool(self, res: "ToolResult") -> None: ...

    def progress(self, cur: int, total: int, name: str) -> None: ...

    def progress_done(self) -> None: ...


class RunLog:
    """Лог-файл одного пайплайна (+ манифест для этапов переименования).

    Файлы фиксированные (`<пайплайн>.log` / `<пайплайн>.jsonl`), запуски
    дописываются в конец. При превышении лимита размера файла (`max_bytes`)
    старые записи отбрасываются: сохраняется самый свежий хвост, обрезанный
    по границе строки/записи.
    """

    def __init__(self, path: Path, console: Console,
                 manifest_path: Optional[Path] = None, level: str = "INFO",
                 tool_output_full: bool = False,
                 max_bytes: int = 0,
                 log_format: str = "text") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.console = console
        self.level = level.upper()
        self._threshold = LEVELS.get(self.level, 20)
        self.tool_output_full = tool_output_full
        self.max_bytes = max(0, int(max_bytes))
        self.log_format = log_format if log_format in ("text", "jsonl") else "text"
        # RLock: tool() держит блокировку на весь вызов, а внутренние записи
        # (через _write_force/_emit) захватывают её повторно в том же потоке
        self._lock = threading.RLock()
        self._start = time.monotonic()
        self._stage_t0 = self._start
        self.stages: list[StageSummary] = []
        self._sizes: dict[Path, int] = {}
        self._fh = open(self.path, "a", encoding="utf-8")
        self._sizes[self.path] = self._size_of(self.path)
        self.manifest_path = Path(manifest_path) if manifest_path else None
        self._mfh = (open(self.manifest_path, "a", encoding="utf-8")
                     if self.manifest_path else None)
        if self.manifest_path is not None:
            self._sizes[self.manifest_path] = self._size_of(self.manifest_path)

    @staticmethod
    def _size_of(path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:
            return 0

    def elapsed(self) -> float:
        """Время с момента создания лога (секунды)."""
        return time.monotonic() - self._start

    def _handle(self, path: Path):
        return self._mfh if path == self.manifest_path else self._fh

    def _trim(self, path: Path, keep: int, marker: Optional[str],
              record_start: bool) -> int:
        """Оставить в файле самый свежий хвост (≈ половина лимита)."""
        fh = self._handle(path)
        if fh is not None:
            try:
                fh.close()
            except OSError:  # pragma: no cover - защита от нестандартного окружения
                pass
        try:
            data = path.read_bytes()
        except OSError:
            data = b""
        head = marker.encode("utf-8") if marker else b""
        cut = _line_cut(data, max(0, len(data) - keep), record_start=record_start)
        size = len(head) + len(data) - cut
        path.write_bytes(head + data[cut:])
        self._sizes[path] = size
        new_fh = open(path, "a", encoding="utf-8")
        if path == self.manifest_path:
            self._mfh = new_fh
        else:
            self._fh = new_fh
        return size

    def _append(self, path: Path, text: str, *,
                marker: Optional[Callable[[], str]] = None,
                record_start: bool = True) -> None:
        """Записать текст в файл; при превышении лимита обрезать старые записи."""
        data = text.encode("utf-8")
        size = self._sizes.get(path, 0)
        if self.max_bytes > 0 and size + len(data) > self.max_bytes:
            marker_text = marker() if marker is not None else None
            head = len(marker_text.encode("utf-8")) if marker_text else 0
            keep = max(0, min(self.max_bytes // 2,
                              self.max_bytes - len(data) - head))
            size = self._trim(path, keep, marker_text, record_start)
        fh = self._handle(path)
        if fh is None:  # pragma: no cover - защита от рассогласования состояния
            return
        fh.write(text)
        fh.flush()
        self._sizes[path] = size + len(data)

    def _log_marker(self) -> str:
        """Строка-маркер о выполненной обрезке файла."""
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        msg = (f"… лог обрезан по лимиту ({format_size(self.max_bytes)}), "
               "сохранены последние записи")
        return self._format_record(ts, "INFO", msg, "log", {}) + "\n"

    def _emit(self, path: Path, text: str) -> None:
        """Записать строку в лог-файл с учётом лимита его размера."""
        self._append(path, text, marker=self._log_marker,
                     record_start=self.log_format != "jsonl")

    def _format_record(self, ts: str, level: str, msg: str, kind: str,
                       fields: dict) -> str:
        if self.log_format == "jsonl":
            record = {"ts": ts.replace(" ", "T"), "level": level,
                      "kind": kind, "msg": msg}
            record.update(fields)
            return json.dumps(record, ensure_ascii=False)
        lines = msg.splitlines() or [""]
        head = f"[{ts}] [{level}] {lines[0]}"
        if len(lines) == 1:
            return head
        # продолжения многострочной записи — с отступом, чтобы запись
        # начиналась с "[дата] [уровень]" и лог оставался построчно разбираемым
        return "\n".join([head, *("    " + line if line else "" for line in lines[1:])])

    def _write(self, level: str, msg: str, kind: str = "log", **fields) -> None:
        if LEVELS.get(level, 20) < self._threshold:
            return
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        text = self._format_record(ts, level, msg, kind, fields) + "\n"
        with self._lock:
            self._emit(self.path, text)

    def _write_force(self, level: str, msg: str, kind: str = "log", **fields) -> None:
        """Запись в файл в обход порога уровня (вывод внешних утилит)."""
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        text = self._format_record(ts, level, msg, kind, fields) + "\n"
        with self._lock:
            self._emit(self.path, text)

    def begin_pipeline(self, name: str, folder: Path,
                       opts: Optional[Options] = None,
                       encoding: Optional[str] = None) -> None:
        """Шапка запуска в файл лога."""
        self._stage_t0 = time.monotonic()
        started = time.strftime("%Y-%m-%d %H:%M:%S")
        self._write("INFO", f"vault_gates {__version__}: запуск {started}", kind="header")
        self._write("INFO", f"Пайплайн: {name}; папка: {folder}; cwd: {Path.cwd()}",
                    kind="header")
        if opts is not None:
            self._write("INFO", f"Опции: {format_options(opts)}", kind="header")
        if encoding:
            self._write("INFO", f"Кодирование: {encoding}", kind="header")

    def file_info(self, msg: str, **fields) -> None:
        """Строка только в файл лога (в консоль — при -v)."""
        self._write("INFO", msg, kind="file", **fields)
        if self.console.verbose and not self.console.quiet and self._threshold <= LEVELS["INFO"]:
            self.console.info(msg)

    def info(self, msg: str, kind: str = "log", **fields) -> None:
        self._write("INFO", msg, kind=kind, **fields)
        if self._threshold <= LEVELS["INFO"]:
            self.console.info(msg)

    def warn(self, msg: str, kind: str = "log", **fields) -> None:
        self._write("WARN", msg, kind=kind, **fields)
        if self._threshold <= LEVELS["WARN"]:
            self.console.warn(msg)

    def error(self, msg: str, kind: str = "log", **fields) -> None:
        self._write("ERROR", msg, kind=kind, **fields)
        if self._threshold <= LEVELS["ERROR"]:
            self.console.error(msg)

    def debug(self, msg: str) -> None:
        self._write("DEBUG", msg)
        if self._threshold <= LEVELS["DEBUG"]:
            self.console.debug(msg)

    def stage(self, title: str) -> None:
        # заголовки этапов в консоль не печатаются: они уже есть в таблице пайплайна
        self._stage_t0 = time.monotonic()
        self._write("INFO", f"=== {title} ===", kind="stage", title=title)

    def tool(self, res: "ToolResult") -> None:
        cmd = " ".join(shlex.quote(str(c)) for c in res.cmd)
        # при ошибке вывод сохраняется полностью, у успешных вызовов — обрезается
        full = self.tool_output_full or res.rc != 0
        stdout = res.stdout.rstrip() if res.stdout and res.stdout.strip() else ""
        stderr = res.stderr.rstrip() if res.stderr and res.stderr.strip() else ""
        # один захват блокировки на весь вызов: строки одной утилиты не
        # перемежаются с выводом параллельных потоков
        with self._lock:
            self._write_force("TOOL", f"$ {cmd} (rc={res.rc}, {res.sec}s)",
                              kind="tool", argv=[str(c) for c in res.cmd],
                              rc=res.rc, sec=res.sec)
            if stdout:
                text = stdout if full else truncate_tool_output(stdout)
                self._write_force("TOOL", "stdout:\n" + text, kind="tool", stream="stdout")
            if stderr:
                text = stderr if full else truncate_tool_output(stderr)
                self._write_force("TOOL", "stderr:\n" + text, kind="tool", stream="stderr")
        if self.console.verbose and not self.console.quiet:
            self.console.debug(f"$ {cmd} (rc={res.rc}, {res.sec}s)")

    def manifest(self, record: dict) -> None:
        if self._mfh is None or self.manifest_path is None:
            return
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            # манифест обрезается по границе записи и без строки-маркера,
            # чтобы оставался строгим JSONL-потоком схемы {src, dst, action}
            self._append(self.manifest_path, line + "\n", record_start=False)

    @staticmethod
    def _stat_line(label: str, stats: Stats) -> tuple[str, str, str]:
        note = size_note(stats)
        extra = f" bytes: {note}" if note else ""
        disposed = disposal_note(stats)
        line = f"{label}: ok={stats.ok} skip={stats.skip} fail={stats.fail}{extra}"
        if disposed:
            line += f"; исходники: {disposed}"
        return line, note, disposed

    def stat(self, label: str, stats: Stats) -> None:
        sec = max(0.0, time.monotonic() - self._stage_t0)
        self.stages.append(StageSummary(label, stats, sec))
        line, note, disposed = self._stat_line(label, stats)
        self._write("INFO", line, kind="stat", label=label, sec=round(sec, 3),
                    **stats.as_dict())
        if self._threshold <= LEVELS["INFO"] and not self.console.table_mode:
            self.console.stat(stats, label, sec)
            if note:
                self.console.info("  размер: " + note)
            if disposed:
                self.console.info("  исходники: " + disposed)

    def file_stat(self, label: str, stats: Stats) -> None:
        """Строка статистики только в файл лога (без консоли)."""
        line, _note, _disposed = self._stat_line(label, stats)
        self._write("INFO", line, kind="stat", label=label, **stats.as_dict())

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



