"""Этап: фото → PDF."""

from __future__ import annotations

import concurrent.futures as cf
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Optional

from . import context, formats, fsutil, hdr, naming, tools
from .errors import ConversionError, Interrupted
from .report import format_size, reason_text
from .models import Options, Stats, disposal_note
from .runlog import LogSink

PHOTO_EXTS = formats.PHOTO_PDF_EXTS


def _photos_in(directory: Path, log: Optional[LogSink] = None,
               check_apng: bool = True) -> list[Path]:
    result: list[Path] = []
    for path in fsutil.iter_dir_files(directory):
        _stem, ext = naming.split_ext(path.name)
        if not ext or ext.lower() not in PHOTO_EXTS:
            continue
        if check_apng and ext.lower() == "png" and fsutil.is_animated_png(path):
            if log is not None:
                log.warn(f"APNG пропущен (анимация): '{path}'")
            continue
        result.append(path)
    return result


def required_tools(root: Path, opts: Options) -> set[str]:
    """Утилиты этапа, включая HDR-ветки (тонмаппинг, Ultra HDR)."""
    photos = _photos_in(root, check_apng=False)
    for directory in fsutil.iter_subdirs(root):
        photos.extend(_photos_in(directory, check_apng=False))
    if not photos:
        return set()
    need = {"magick"}
    if opts.no_compress:
        need.add("img2pdf")
    infos = hdr.classify_batch(photos)
    if any(info.is_hdr for info in infos.values()):
        need.add("ffmpeg")
    if any(info.kind == hdr.KIND_ULTRA_HDR for info in infos.values()):
        need.add(hdr.UHDR_CAPABILITY)
    return need


def _tone_mapped_sources(photos: list[Path], dst: Path, log: LogSink,
                         infos: dict[str, hdr.HdrInfo]) -> tuple[list[Path], Optional[Path]]:
    """Заменить HDR-фото на тонмапнутые SDR-PNG (временный каталог рядом с dst).

    PDF не умеет HDR: фото с картой усиления (Ultra HDR) и HDR-пиксели
    тонмапятся в SDR, в лог пишется предупреждение.
    """
    pairs = [(p, infos.get(str(p), hdr.HdrInfo())) for p in photos]
    hdr_photos = [(p, info) for p, info in pairs if info.is_hdr]
    if not hdr_photos:
        return list(photos), None
    tone_dir = Path(tempfile.mkdtemp(prefix=f"{fsutil.TMP_PREFIX}pdfhdr-", dir=str(dst.parent)))
    try:
        replacement: dict[Path, Path] = {}
        for index, (photo, info) in enumerate(hdr_photos):
            out = tone_dir / f"{index:03d}.png"
            hdr.tonemap_to_srgb_png(photo, info, out, log)
            log.warn(f"HDR → SDR (тонмаппинг): '{photo}' — {info.detail}; "
                     "в PDF HDR не сохраняется")
            replacement[photo] = out
    except Exception:
        shutil.rmtree(tone_dir, ignore_errors=True)
        raise
    return [replacement.get(p, p) for p in photos], tone_dir


def _make_pdf(photos: list[Path], dst: Path, opts: Options, log: LogSink,
              infos: Optional[dict[str, hdr.HdrInfo]] = None) -> None:
    sources, tone_dir = _tone_mapped_sources(photos, dst, log, infos or {})
    try:
        if opts.no_compress:
            tmpdir = Path(tempfile.mkdtemp(prefix=f"{fsutil.TMP_PREFIX}pdf-",
                                           dir=str(dst.parent)))
            try:
                normalized: list[Path] = []
                for i, photo in enumerate(sources):
                    out = tmpdir / f"{i:03d}.png"
                    res = tools.run_tool(["magick", str(photo), "-auto-orient", str(out)],
                                         log=log)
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
            cmd = ["magick", *[str(p) for p in sources], "-auto-orient"]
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
    finally:
        if tone_dir is not None:
            shutil.rmtree(tone_dir, ignore_errors=True)


def _process_target(photos: list[Path], dst: Path, opts: Options, log: LogSink,
                    stats: Stats,
                    infos: Optional[dict[str, hdr.HdrInfo]] = None) -> bool:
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
        _make_pdf(photos, dst, opts, log, infos)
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


def _build_tasks(root: Path, log: LogSink) -> list[tuple[list[Path], Path, Optional[Path]]]:
    """Собрать задания: (фото, целевой PDF, папка для уборки или None)."""
    tasks: list[tuple[list[Path], Path, Optional[Path]]] = []
    seen_dst: set[str] = set()

    def add_task(photos: list[Path], dst: Path, directory: Optional[Path]) -> None:
        chosen = dst
        if fsutil.path_key(dst) in seen_dst:
            chosen = fsutil.free_name(dst, seen_dst)
            log.warn(f"Конфликт имени PDF: '{dst}' уже занят — используется '{chosen}'")
        seen_dst.add(fsutil.path_key(chosen))
        tasks.append((photos, chosen, directory))

    for stem, photos in sorted(_group_by_stem(_photos_in(root, log)).items()):
        add_task(photos, root / f"{stem}.pdf", None)

    subdirs = sorted(fsutil.iter_subdirs(root),
                     key=lambda p: (-len(p.relative_to(root).parts), str(p)))
    for directory in subdirs:
        photos = _photos_in(directory, log)
        if not photos:
            continue
        add_task(photos, directory.parent / f"{directory.name}.pdf", directory)
    return tasks


def run(root: Path, opts: Options, log: LogSink) -> Stats:
    log.stage("Этап: фото → PDF")
    stats = Stats()
    tasks = _build_tasks(root, log)

    if tasks:
        need = {"magick"}
        if opts.no_compress:
            need.add("img2pdf")
        tools.require_tools(sorted(need))

    all_photos = [photo for photos, _dst, _directory in tasks for photo in photos]
    infos = hdr.classify_batch(all_photos, log)
    hdr_need: set[str] = set()
    if any(info.is_hdr for info in infos.values()):
        hdr_need.add("ffmpeg")
    if any(info.kind == hdr.KIND_ULTRA_HDR for info in infos.values()):
        hdr_need.add(hdr.UHDR_CAPABILITY)
    hdr.require_capabilities(hdr_need)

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
        ok = _process_target(photos, dst, opts, log, local, infos)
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

