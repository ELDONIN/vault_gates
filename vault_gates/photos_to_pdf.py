"""Этап: фото → PDF (логика legacy !04)."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from . import fsutil, naming, tools
from .errors import ConversionError, Interrupted
from .models import Options, Stats

PHOTO_EXTS = {"jpg", "jpeg", "png", "bmp", "tif", "tiff", "webp"}


def _photos_in(directory: Path, log) -> list[Path]:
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
        if ext.lower() == "png" and fsutil.is_animated_png(path):
            log.warn(f"APNG пропущен (анимация): '{path}'")
            continue
        result.append(path)
    return result


def _subdirs(root: Path) -> list[Path]:
    result: list[Path] = []
    for dirpath, dirnames, _files in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if d.lower() not in fsutil.SKIP_DIRS and not d.startswith("."))
        for name in dirnames:
            result.append(Path(dirpath) / name)
    return result


def required_tools(root: Path, opts: Options) -> set[str]:
    has_photos = bool(_raw_photos(root)) or any(bool(_raw_photos(d)) for d in _subdirs(root))
    if not has_photos:
        return set()
    need = {"magick"}
    if opts.no_compress:
        need.add("img2pdf")
    return need


def _raw_photos(directory: Path) -> list[Path]:
    """Фото в каталоге без проверки APNG (для preflight)."""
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
        if ext and ext.lower() in PHOTO_EXTS:
            result.append(path)
    return result


def _tool_error(name: str, res) -> str:
    tail = tools.tail(res.stderr) or tools.tail(res.stdout)
    msg = f"{name} завершился с кодом {res.rc}"
    if tail:
        msg += f":\n{tail}"
    return msg


def _make_pdf(photos: list[Path], dst: Path, opts: Options, log) -> None:
    if opts.no_compress:
        tmpdir = Path(tempfile.mkdtemp(prefix=f"{fsutil.TMP_PREFIX}pdf-", dir=str(dst.parent)))
        try:
            normalized: list[Path] = []
            for i, photo in enumerate(photos):
                out = tmpdir / f"{i:03d}.png"
                res = tools.run_tool(["magick", str(photo), "-auto-orient", str(out)], log=log)
                if res.rc != 0 or not out.exists() or out.stat().st_size == 0:
                    raise ConversionError(_tool_error("magick", res))
                normalized.append(out)
            tmp = fsutil.temp_path_for(dst)
            try:
                res = tools.run_tool(
                    ["img2pdf", *[str(p) for p in normalized], "-o", str(tmp)], log=log)
                if res.rc != 0 or not tmp.exists() or tmp.stat().st_size == 0:
                    raise ConversionError(_tool_error("img2pdf", res))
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
            raise ConversionError(_tool_error("magick", res))
        os.replace(tmp, dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _process_target(photos: list[Path], dst: Path, opts: Options, log,
                    stats: Stats, deleted: list[int]) -> bool:
    if dst.exists() and not opts.overwrite:
        log.file_info(f"Пропуск: '{dst}' уже существует")
        stats.skip += 1
        return False
    try:
        if opts.dry_run:
            names = ", ".join(p.name for p in photos)
            log.info(f"[dry-run] PDF: '{dst.name}' <- {names}")
            stats.ok += 1
            return False
        _make_pdf(photos, dst, opts, log)
        stats.ok += 1
        suffix = f" ({len(photos)} фото)" if len(photos) > 1 else ""
        log.info(f"Создан: {dst}{suffix}")
        if not opts.keep_source:
            for photo in photos:
                try:
                    photo.unlink()
                    deleted[0] += 1
                except OSError as exc:
                    log.warn(f"Не удалось удалить '{photo}': {exc}")
        return True
    except Interrupted:
        raise
    except Exception as exc:
        stats.fail += 1
        log.error(f"Ошибка конвертации '{dst}': {exc}")
        return False


def run(root: Path, opts: Options, log) -> Stats:
    log.stage("Этап: фото → PDF")
    need = required_tools(root, opts)
    if need:
        tools.require_tools(sorted(need))

    stats = Stats()
    deleted = [0]

    for photo in _photos_in(root, log):
        if tools.CANCEL.is_set():
            raise Interrupted()
        dst = root / f"{photo.stem}.pdf"
        _process_target([photo], dst, opts, log, stats, deleted)

    subdirs = sorted(_subdirs(root),
                     key=lambda p: (-len(p.relative_to(root).parts), str(p)))
    for directory in subdirs:
        if tools.CANCEL.is_set():
            raise Interrupted()
        photos = _photos_in(directory, log)
        if not photos:
            continue
        dst = directory.parent / f"{directory.name}.pdf"
        ok = _process_target(photos, dst, opts, log, stats, deleted)
        if ok and not opts.keep_source:
            try:
                if directory.exists() and not any(directory.iterdir()):
                    directory.rmdir()
                    log.info(f"Удалена пустая папка: {directory}")
            except OSError:
                pass

    log.stat(f"photos_to_PDF ({root.name})", stats)
    if not opts.dry_run:
        log.file_info(f"Удалено исходных фото: {deleted[0]}")
    return stats

