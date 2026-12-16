"""Логирование запуска: файл, консоль, манифест JSONL."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
import threading
import time
from dataclasses import fields
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import __version__
from .models import Options, PipelineSummary, StageSummary, Stats, disposal_note
from .table import fit_table, render_table

LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40}
TOOL_OUTPUT_LIMIT = 2000

# Коды причин пропуска/действий -> человекочитаемый текст
REASON_RU = {
    "prefix": "защищённый префикс",
    "canonical": "уже каноническое имя",
    "ext": "нормализация расширения",
    "no-date": "нет даты",
    "date": "дата в имени",
    "already-target": "уже целевой формат",
    "exists": "целевой файл уже существует",
    "target-busy": "цель занята другим заданием",
    "not-smaller": "результат не меньше исходника",
    "dry-run": "dry-run",
    "error": "ошибка",
    "apng": "APNG (анимация)",
    "audio-already-opus": "аудио уже Opus",
    "already-marked": "маркер уже стоит",
    "no-mark": "маркера нет",
}


def reason_text(code: str) -> str:
    """Человекочитаемое описание причины пропуска (неизвестный код — как есть)."""
    return REASON_RU.get(code, code)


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
        note = _size_note(summary.stats)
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

def format_options(opts: Options) -> str:
    """Не-дефолтные опции запуска одной строкой (для шапки лога)."""
    defaults = Options()
    parts: list[str] = []
    for f in fields(defaults):
        value = getattr(opts, f.name, None)
        if value == getattr(defaults, f.name):
            continue
        parts.append(f"{f.name}={value}")
    return ", ".join(parts) if parts else "(все по умолчанию)"


def _short_label(label: str, folder: str) -> str:
    """Убрать из подписи этапа хвост «(папка)», если он дублирует заголовок пайплайна."""
    suffix = f" ({folder})"
    return label[:-len(suffix)] if folder and label.endswith(suffix) else label


def format_summary(rows: list[PipelineSummary], total_sec: float,
                   style: str = "plain",
                   max_width: Optional[int] = None,
                   title_painter: Optional[Callable[[str], str]] = None) -> list[str]:
    """Итоговая таблица: по строке на этап, выровненные колонки."""
    headers = ["пайплайн", "этап", "ok", "skip", "fail", "время"]
    aligns = ["l", "l", "r", "r", "r", "r"]
    body: list[list[str]] = []
    last_pipeline: Optional[str] = None
    for row in rows:
        if not row.stages:
            body.append([row.name, "—", str(row.stats.ok), str(row.stats.skip),
                         str(row.stats.fail), f"{row.sec:.1f} с"])
            last_pipeline = row.name
            continue
        for stage in row.stages:
            name = row.name if row.name != last_pipeline else ""
            body.append([name, _short_label(stage.label, row.folder.name),
                         str(stage.stats.ok), str(stage.stats.skip),
                         str(stage.stats.fail), f"{stage.sec:.1f} с"])
            last_pipeline = row.name
    title = f"Итого за запуск: {total_sec:.1f} с"
    if not body:
        return [title_painter(title) if title_painter else title]
    if style == "plain":
        return render_table(headers, body, aligns, style="plain",
                            title=title, title_painter=title_painter)
    if max_width is not None:
        headers, body, aligns = fit_table(headers, body, aligns, style, max_width,
                                          shrink_order=[1, 0])
    return render_table(headers, body, aligns, style=style, title=title,
                        title_painter=title_painter)


def format_stage_table(summary: PipelineSummary, style: str = "box",
                       max_width: Optional[int] = None,
                       title_painter: Optional[Callable[[str], str]] = None) -> list[str]:
    """Таблица этапов одного пайплайна (для печати по завершении пайплайна)."""
    headers = ["этап", "ok", "skip", "fail", "размер", "время"]
    aligns = ["l", "r", "r", "r", "l", "r"]
    folder = summary.folder.name
    body: list[list[str]] = [
        [_short_label(st.label, folder), str(st.stats.ok), str(st.stats.skip),
         str(st.stats.fail), _size_note(st.stats) or "—", f"{st.sec:.1f} с"]
        for st in summary.stages
    ]
    if not body:
        body = [["—", str(summary.stats.ok), str(summary.stats.skip),
                 str(summary.stats.fail), _size_note(summary.stats) or "—",
                 f"{summary.sec:.1f} с"]]
    title = summary.name
    if style == "plain":
        return render_table(headers, body, aligns, style="plain",
                            title_painter=title_painter)
    if max_width is not None:
        headers, body, aligns = fit_table(headers, body, aligns, style, max_width,
                                          shrink_order=[0], drop_order=[4])
    return render_table(headers, body, aligns, style=style, title=title,
                        title_painter=title_painter)


def _size_note(stats: Stats) -> str:
    if not (stats.bytes_before and stats.bytes_after):
        return ""
    pct = 100.0 * stats.bytes_after / stats.bytes_before
    return (f"{stats.bytes_before / 1e6:.1f} МБ → "
            f"{stats.bytes_after / 1e6:.1f} МБ ({pct:.1f}%)")


_SIZE_UNITS = ((1_000_000_000, "ГБ"), (1_000_000, "МБ"), (1_000, "КБ"))


def format_size(nbytes: int) -> str:
    """Размер в десятичных КБ/МБ/ГБ (как в строке статистики «размер: … МБ»)."""
    for scale, unit in _SIZE_UNITS:
        if nbytes >= scale:
            return f"{nbytes / scale:.1f} {unit}"
    return f"{nbytes} Б"


class LogQuota:
    """Лимит суммарного размера «своих» логов в каталоге.

    Свои файлы — только `<пайплайн>_YYYYmmdd_HHMMSS[_N].log/.jsonl` для
    известных пайплайнов; посторонние файлы в каталоге не учитываются и не
    удаляются. При нехватке места удаляются самые старые завершённые запуски
    целиком парой (.log + .jsonl). Файлы текущего запуска защищены и никогда
    не обрезаются: один большой запуск может временно превысить лимит.
    """

    def __init__(self, log_dir: Path, max_bytes: int, prefixes: Iterable[str]) -> None:
        self.log_dir = Path(log_dir)
        self.max_bytes = max(0, int(max_bytes))
        names = sorted({p for p in prefixes if p}, key=len, reverse=True)
        self._re = (re.compile(
            r"^(?:" + "|".join(re.escape(p) for p in names) +
            r")_(?P<ts>\d{8}_\d{6})(?:_(?P<counter>\d+))?\.(?:log|jsonl)$")
            if names else None)
        self._lock = threading.Lock()
        self._sizes: dict[Path, int] = {}
        self._protected: set[Path] = set()
        self.scan()

    @property
    def enabled(self) -> bool:
        return self.max_bytes > 0 and self._re is not None

    def _owned(self, name: str) -> bool:
        return self._re is not None and self._re.match(name) is not None

    def scan(self) -> int:
        """Пересчитать размеры «своих» файлов в каталоге логов."""
        sizes: dict[Path, int] = {}
        if self._re is not None:
            try:
                entries = list(self.log_dir.iterdir())
            except OSError:
                entries = []
            for path in entries:
                if path.is_symlink() or not self._owned(path.name):
                    continue
                try:
                    if path.is_file():
                        sizes[path] = path.stat().st_size
                except OSError:
                    continue
        with self._lock:
            self._sizes = sizes
            return sum(sizes.values())

    def protect(self, path: Path) -> None:
        """Защитить файл текущего запуска от удаления при чистке."""
        with self._lock:
            self._protected.add(Path(path))

    def unprotect(self, path: Path) -> None:
        with self._lock:
            self._protected.discard(Path(path))

    def _group_bases_oldest(self) -> list[str]:
        """Базы запусков от самого старого к новому (по таймстампу в имени)."""
        keys: dict[str, tuple[str, int]] = {}
        for path in self._sizes:
            match = self._re.match(path.name) if self._re is not None else None
            if match is None:
                continue
            base = path.name.rsplit(".", 1)[0]
            keys[base] = (match.group("ts"), int(match.group("counter") or 1))
        return sorted(keys, key=lambda base: keys[base])

    def _prune_locked(self) -> int:
        """Удалить старые запуски, пока суммарный размер не уложится в лимит."""
        total = sum(self._sizes.values())
        if total <= self.max_bytes:
            return total
        for base in self._group_bases_oldest():
            if total <= self.max_bytes:
                break
            group = [p for p in self._sizes if p.name.rsplit(".", 1)[0] == base]
            # запуск удаляется только целиком; файлы текущего запуска не трогаем
            if any(p in self._protected for p in group):
                continue
            for path in group:
                size = self._sizes.get(path, 0)
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    continue
                self._sizes.pop(path, None)
                total -= size
        return total

    def prune(self) -> int:
        """Удалить старые запуски, пока суммарный размер не уложится в лимит."""
        with self._lock:
            if not self.enabled:
                return sum(self._sizes.values())
            return self._prune_locked()

    def account(self, path: Path, nbytes: int) -> bool:
        """Учесть запись nbytes в path; при нехватке удалить старые запуски.

        Возвращает True, если после записи лимит соблюдён (или лимит отключён),
        и False, если лимит превышен файлами текущего запуска.
        """
        path = Path(path)
        with self._lock:
            self._sizes[path] = self._sizes.get(path, 0) + nbytes
            self._protected.add(path)
            if not self.enabled:
                return True
            return self._prune_locked() <= self.max_bytes


class RunLog:
    """Лог-файл одного пайплайна (+ манифест для этапов переименования)."""

    def __init__(self, path: Path, console: Console,
                 manifest_path: Optional[Path] = None, level: str = "INFO",
                 tool_output_full: bool = False,
                 quota: Optional[LogQuota] = None,
                 log_format: str = "text") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.console = console
        self.level = level.upper()
        self._threshold = LEVELS.get(self.level, 20)
        self.tool_output_full = tool_output_full
        self.quota = quota
        self.log_format = log_format if log_format in ("text", "jsonl") else "text"
        self._quota_warned = False
        self._lock = threading.Lock()
        self._start = time.monotonic()
        self._stage_t0 = self._start
        self.stages: list[StageSummary] = []
        self._fh = open(self.path, "a", encoding="utf-8")
        self.manifest_path = Path(manifest_path) if manifest_path else None
        self._mfh = (open(self.manifest_path, "a", encoding="utf-8")
                     if self.manifest_path else None)
        if self.quota is not None:
            self.quota.protect(self.path)
            if self.manifest_path is not None:
                self.quota.protect(self.manifest_path)

    def elapsed(self) -> float:
        """Время с момента создания лога (секунды)."""
        return time.monotonic() - self._start

    def _emit(self, fh, path: Path, text: str) -> None:
        """Записать строку в файл с учётом лимита каталога логов."""
        fits = True
        if self.quota is not None:
            fits = self.quota.account(path, len(text.encode("utf-8")))
        fh.write(text)
        fh.flush()
        if not fits:
            self._warn_quota()

    def _warn_quota(self) -> None:
        if self._quota_warned or self.quota is None:
            return
        self._quota_warned = True
        self.console.warn(
            f"Достигнут лимит каталога логов ({format_size(self.quota.max_bytes)}): "
            "старые логи удалены, запись в текущий лог продолжается")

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
            self._emit(self._fh, self.path, text)

    def _write_force(self, level: str, msg: str, kind: str = "log", **fields) -> None:
        """Запись в файл в обход порога уровня (вывод внешних утилит)."""
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        text = self._format_record(ts, level, msg, kind, fields) + "\n"
        with self._lock:
            self._emit(self._fh, self.path, text)

    def begin_pipeline(self, name: str, folder: Path,
                       opts: Optional[Options] = None) -> None:
        """Шапка запуска в файл лога."""
        self._stage_t0 = time.monotonic()
        started = time.strftime("%Y-%m-%d %H:%M:%S")
        self._write("INFO", f"vault_gates {__version__}: запуск {started}", kind="header")
        self._write("INFO", f"Пайплайн: {name}; папка: {folder}; cwd: {Path.cwd()}",
                    kind="header")
        if opts is not None:
            self._write("INFO", f"Опции: {format_options(opts)}", kind="header")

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

    def tool(self, res) -> None:
        cmd = " ".join(shlex.quote(str(c)) for c in res.cmd)
        self._write_force("TOOL", f"$ {cmd} (rc={res.rc}, {res.sec}s)",
                          kind="tool", argv=[str(c) for c in res.cmd],
                          rc=res.rc, sec=res.sec)
        # при ошибке вывод сохраняется полностью, у успешных вызовов — обрезается
        full = self.tool_output_full or res.rc != 0
        if res.stdout and res.stdout.strip():
            body = res.stdout.rstrip()
            text = body if full else truncate_tool_output(body)
            self._write_force("TOOL", "stdout:\n" + text, kind="tool", stream="stdout")
        if res.stderr and res.stderr.strip():
            body = res.stderr.rstrip()
            text = body if full else truncate_tool_output(body)
            self._write_force("TOOL", "stderr:\n" + text, kind="tool", stream="stderr")
        if self.console.verbose and not self.console.quiet:
            self.console.debug(f"$ {cmd} (rc={res.rc}, {res.sec}s)")

    def manifest(self, record: dict) -> None:
        if self._mfh is None or self.manifest_path is None:
            return
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            self._emit(self._mfh, self.manifest_path, line + "\n")

    @staticmethod
    def _stat_line(label: str, stats: Stats) -> tuple[str, str, str]:
        note = _size_note(stats)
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
                if self.quota is not None:
                    self.quota.unprotect(self.path)
                    if self.manifest_path is not None:
                        self.quota.unprotect(self.manifest_path)

