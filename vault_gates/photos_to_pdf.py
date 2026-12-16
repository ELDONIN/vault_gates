"""Этап: фото → PDF."""

from __future__ import annotations

import concurrent.futures as cf
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Optional

from . import context, formats, fsutil, naming, tools
from .errors import ConversionError, Interrupted
from .logging_setup import format_size, reason_text
from .models import Options, Stats, disposal_note

PHOTO_EXTS = formats.PHOTO_PDF_EXTS


def _photos_in(directory: Path, log=None, check_apng: bool = True) -> list[Path]:
    result: list[Path] = []
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name)
    except OSError:
        return result
    for path in entries:
        if path.name.startswith(fsutil.TMP_PREFIX):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        _stem, ext = naming.split_ext(path.name)
        if not ext or ext.lower() not in PHOTO_EXTS:
            continue
        if check_apng and ext.lower() == "png" and fsutil.is_animated_png(path):
            if log is not None:
                log.warn(f"APNG пропущен (анимация): '{path}'")
            continue
        result.append(path)
    return result


def _subdirs(root: Path) -> list[Path]:
    result: list[Path] = []
    for dirpath, dirnames, _files in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not fsutil.is_skip_dir(d))
        for name in dirnames:
            result.append(Path(dirpath) / name)
    return result


def required_tools(root: Path, opts: Options) -> set[str]:
    has_photos = (bool(_photos_in(root, check_apng=False))
                  or any(bool(_photos_in(d, check_apng=False)) for d in _subdirs(root)))
    if not has_photos:
        return set()
    need = {"magick"}
    if opts.no_compress:
        need.add("img2pdf")
    return need


def _make_pdf(photos: list[Path], dst: Path, opts: Options, log) -> None:
    if opts.no_compress:
        tmpdir = Path(tempfile.mkdtemp(prefix=f"{fsutil.TMP_PREFIX}pdf-", dir=str(dst.parent)))
        try:
            normalized: list[Path] = []
            for i, photo in enumerate(photos):
                out = tmpdir / f"{i:03d}.png"
                res = tools.run_tool(["magick", str(photo), "-auto-orient", str(out)], log=log)
                if res.rc != 0 or not out.exists() or out.stat().st_size == 0:
                    raise ConversionError(tools.tool_error("magick", res))
                normalized.append(out)
            tmp = fsutil.temp_path_for(dst)
            try:
                res = tools.run_tool(
                    ["img2pdf", *[str(p) for p in normalized], "-o", str(tmp)], log=log)
                if res.rc != 0 or not tmp.exists() or tmp.stat().st_size == 0:
                    raise ConversionError(tools.tool_error("img2pdf", res))
                os.replace(tmp, dst)
            except Exception:
                tmp.unlink(missing_ok=True)
                raise
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        return

    tmp = fsutil.temp_path_for(dst)
    try:
        cmd = ["magick", *[str(p) for p in photos], "-auto-orient"]
        if opts.resize:
            cmd += ["-resize", f"{opts.resize}>"]
        cmd += ["-quality", str(opts.pdf_quality), str(tmp)]
        res = tools.run_tool(cmd, log=log)
        if res.rc != 0 or not tmp.exists() or tmp.stat().st_size == 0:
            raise ConversionError(tools.tool_error("magick", res))
        os.replace(tmp, dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _process_target(photos: list[Path], dst: Path, opts: Options, log,
                    stats: Stats) -> bool:
    if dst.exists() and not opts.overwrite:
        log.file_info(f"SKIPPED '{dst}' ({reason_text('exists')})")
        stats.skip += 1
        return False
    try:
        if opts.dry_run:
            names = ", ".join(p.name for p in photos)
            log.info(f"PLAN '{dst.name}' <- {names} (dry-run)")
            stats.ok += 1
            return False
        _make_pdf(photos, dst, opts, log)
        stats.ok += 1
        parts: list[str] = []
        if len(photos) > 1:
            parts.append(f"{len(photos)} фото")
        try:
            parts.append(format_size(dst.stat().st_size))
        except OSError:
            pass
        suffix = f" ({', '.join(parts)})" if parts else ""
        log.info(f"CREATED '{dst}'{suffix}")
        if not opts.keep_source:
            for photo in photos:
                try:
                    trashed = fsutil.remove_or_trash(photo, opts.trash_dir)
                    if trashed is not None:
                        stats.trashed += 1
                        log.file_info(f"TRASHED '{photo}' -> '{trashed}'")
                    else:
                        stats.deleted += 1
                except OSError as exc:
                    log.warn(f"Не удалось удалить '{photo}': {exc}")
        return True
    except Interrupted:
        raise
    except Exception as exc:
        stats.fail += 1
        log.error(f"FAILED '{dst}': {exc}")
        return False


def _group_by_stem(photos: list[Path]) -> dict[str, list[Path]]:
    """Сгруппировать фото с одинаковым stem (a.png + a.jpg → один a.pdf)."""
    groups: dict[str, list[Path]] = {}
    for photo in photos:
        groups.setdefault(photo.stem, []).append(photo)
    return groups


def _dst_key(dst: Path) -> str:
    return os.path.normcase(os.path.abspath(str(dst)))


def _free_pdf_name(dst: Path, taken: set[str]) -> Path:
    """Свободное имя вида <stem>_001.pdf (не занято заданиями и не существует на диске)."""
    stem = dst.stem
    suffix = dst.suffix or ".pdf"
    counter = 1
    while counter < 1_000_000:
        candidate = dst.with_name(f"{stem}_{counter:03d}{suffix}")
        if _dst_key(candidate) not in taken and not candidate.exists():
            return candidate
        counter += 1
    return dst


def _build_tasks(root: Path, log) -> list[tuple[list[Path], Path, Optional[Path]]]:
    """Собрать задания: (фото, целевой PDF, папка для уборки или None)."""
    tasks: list[tuple[list[Path], Path, Optional[Path]]] = []
    seen_dst: set[str] = set()

    def add_task(photos: list[Path], dst: Path, directory: Optional[Path]) -> None:
        chosen = dst
        if _dst_key(dst) in seen_dst:
            chosen = _free_pdf_name(dst, seen_dst)
            log.warn(f"Конфликт имени PDF: '{dst}' уже занят — используется '{chosen}'")
        seen_dst.add(_dst_key(chosen))
        tasks.append((photos, chosen, directory))

    for stem, photos in sorted(_group_by_stem(_photos_in(root, log)).items()):
        add_task(photos, root / f"{stem}.pdf", None)

    subdirs = sorted(_subdirs(root),
                     key=lambda p: (-len(p.relative_to(root).parts), str(p)))
    for directory in subdirs:
        photos = _photos_in(directory, log)
        if not photos:
            continue
        add_task(photos, directory.parent / f"{directory.name}.pdf", directory)
    return tasks


def run(root: Path, opts: Options, log) -> Stats:
    log.stage("Этап: фото → PDF")
    stats = Stats()
    tasks = _build_tasks(root, log)

    if tasks:
        need = {"magick"}
        if opts.no_compress:
            need.add("img2pdf")
        tools.require_tools(sorted(need))

    if not tasks:
        log.stat(f"photos_to_PDF ({root.name})", stats)
        if not opts.dry_run:
            log.file_info("Исходные фото: 0")
        return stats

    total = len(tasks)
    workers = max(1, min(opts.effective_jobs(), total))
    done = 0
    lock = threading.Lock()

    def work(task: tuple[list[Path], Path, Optional[Path]]):
        nonlocal done
        photos, dst, directory = task
        if context.current().cancelled:
            raise Interrupted()
        local = Stats()
        ok = _process_target(photos, dst, opts, log, local)
        with lock:
            done += 1
            log.progress(done, total, dst.name)
        return ok, directory, local

    try:
        if workers <= 1:
            results = [work(task) for task in tasks]
        else:
            executor = cf.ThreadPoolExecutor(max_workers=workers)
            try:
                results = list(executor.map(work, tasks))
            finally:
                executor.shutdown(wait=True, cancel_futures=True)
    finally:
        log.progress_done()

    cleanup_dirs: list[Path] = []
    for ok, directory, local in results:
        stats.merge(local)
        if ok and directory is not None:
            cleanup_dirs.append(directory)

    if not opts.keep_source:
        for directory in cleanup_dirs:
            try:
                if directory.exists() and not any(directory.iterdir()):
                    directory.rmdir()
                    log.file_info(f"RMDIR '{directory}'")
            except OSError:
                pass

    log.stat(f"photos_to_PDF ({root.name})", stats)
    if not opts.dry_run:
        log.file_info(f"Исходные фото: {disposal_note(stats) or '0'}")
    return stats

