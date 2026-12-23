"""Этапы добавления и снятия маркера неуверенности `~` в именах медиафайлов."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from . import context, fsutil, naming
from .errors import Interrupted
from .report import reason_text
from .models import Options, Stats
from .runlog import LogSink

_COUNTER_RE = re.compile(r"(_\d{3,})$")


def _canonical_add_mark(name: str, canon: dict, position: str) -> str:
    """Вставить `~` в каноническое имя (префикс или перед суффиксом/счётчиком)."""
    if position == "prefix":
        return "~" + name
    stem, ext = naming.split_ext(name)
    if canon.get("counter"):
        m = _COUNTER_RE.search(stem)
        if m:
            return f"{stem[:m.start()]}~{m.group(1)}.{ext}"
    return f"{stem}~.{ext}"


def _canonical_remove_mark(name: str, canon: dict) -> str:
    """Убрать `~` из канонического имени, сохранив остальные части как есть."""
    if canon.get("mark_at_prefix") and name.startswith("~"):
        return name[1:]
    stem, ext = naming.split_ext(name)
    idx = stem.find("~")
    if idx == -1:
        return name
    new_stem = stem[:idx] + stem[idx + 1:]
    return f"{new_stem}.{ext}" if ext else new_stem


def _split_marks(name: str) -> tuple[bool, str]:
    """Для неканонических имён: (есть ли маркер, имя без маркеров)."""
    marked = False
    while name.startswith("~"):
        marked = True
        name = name[1:]
    stem, ext = naming.split_ext(name)
    while stem.endswith("~"):
        marked = True
        stem = stem[:-1]
    clean = f"{stem}.{ext}" if ext else stem
    return marked, clean


def _add_mark(name: str, opts: Options) -> tuple[Optional[str], str]:
    """Вернуть (новое имя | None, причина). None — файл уже помечен."""
    canon = naming.parse_canonical(name)
    if canon:
        if canon["mark"]:
            return None, "already-marked"
        return _canonical_add_mark(name, canon, opts.mark_position), "add-mark"
    marked, _clean = _split_marks(name)
    if marked:
        return None, "already-marked"
    stem, ext = naming.split_ext(name)
    if opts.mark_position == "prefix":
        return f"~{name}", "add-mark"
    return f"{stem}~.{ext}", "add-mark"


def _remove_mark(name: str) -> tuple[Optional[str], str]:
    """Вернуть (новое имя | None, причина). None — маркера нет."""
    canon = naming.parse_canonical(name)
    if canon:
        if not canon["mark"]:
            return None, "no-mark"
        new_name = _canonical_remove_mark(name, canon)
        if new_name == name:
            return None, "no-mark"
        return new_name, "remove-mark"
    marked, clean = _split_marks(name)
    if not marked or not clean or clean == name:
        return None, "no-mark"
    return clean, "remove-mark"


def _run(root: Path, opts: Options, log: LogSink, mode: str) -> Stats:
    stats = Stats()
    title = "Этап добавления маркера ~" if mode == "add" else "Этап снятия маркера ~"
    log.stage(f"{title}: {root.name}")
    files = fsutil.iter_files(root, naming.MEDIA_EXTS)
    for src in files:
        if context.current().cancelled:
            raise Interrupted()
        try:
            if opts.prefix_protect and src.name.startswith(opts.prefix_protect):
                stats.skip += 1
                log.file_info(f"SKIPPED '{src}' ({reason_text('prefix')})")
                log.manifest({"src": str(src), "dst": None, "action": "skipped",
                              "reason": "prefix"})
                continue
            if mode == "add":
                new_name, reason = _add_mark(src.name, opts)
            else:
                new_name, reason = _remove_mark(src.name)
            if new_name is None:
                stats.skip += 1
                log.file_info(f"SKIPPED '{src}' ({reason_text(reason)})")
                log.manifest({"src": str(src), "dst": None, "action": "skipped",
                              "reason": reason})
                continue
            dst = src.parent / new_name
            if dst == src or dst.exists():
                stats.skip += 1
                log.warn(f"SKIPPED '{src}' (имя занято: '{new_name}')")
                log.manifest({"src": str(src), "dst": None, "action": "skipped",
                              "reason": "exists"})
                continue
            if opts.dry_run:
                log.info(f"PLAN '{src.name}' -> '{dst.name}' (dry-run)")
                stats.ok += 1
                continue
            try:
                naming.rename_no_clobber(src, dst)
            except FileExistsError:
                stats.skip += 1
                log.warn(f"SKIPPED '{src}' (имя занято: '{new_name}')")
                log.manifest({"src": str(src), "dst": None, "action": "skipped",
                              "reason": "exists"})
                continue
            stats.ok += 1
            log.file_info(f"RENAMED '{src}' -> '{dst}'")
            log.manifest({"src": str(src), "dst": str(dst), "action": "renamed",
                          "reason": reason})
        except Interrupted:
            raise
        except Exception as exc:
            stats.fail += 1
            log.error(f"FAILED '{src}': {exc}")
            log.manifest({"src": str(src), "dst": None, "action": "failed",
                          "reason": str(exc)})
    label = "Добавление ~" if mode == "add" else "Снятие ~"
    log.stat(f"{label} ({root.name})", stats)
    return stats


def run_add(root: Path, opts: Options, log: LogSink) -> Stats:
    """Добавить маркер неуверенности `~` всем медиафайлам в папке (рекурсивно)."""
    return _run(root, opts, log, "add")


def run_remove(root: Path, opts: Options, log: LogSink) -> Stats:
    """Снять маркер неуверенности `~` со всех помеченных медиафайлов в папке."""
    return _run(root, opts, log, "remove")
