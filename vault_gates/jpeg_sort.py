"""Пайплайн `!05_jpeg_sort`: JPEG XL → JPEG (восстановление из битстрима) и раскладка по EXIF.

Этапы:
1. `jxl_restore` — для каждого `.jxl` пробует lossless-восстановление исходного
   JPEG из битстрима (`djxl -J`); если восстановить нельзя — файл остаётся
   `.jxl`. Исходный `.jxl` после успеха удаляется (или в корзину при `--trash`).
2. `sort_photos` — раскладывает файлы по корзинам внутри папки пайплайна:
   фото (`jpg`/`jpeg`/`jxl`) с EXIF → `with_exif/`, без EXIF → `without_exif/`,
   всё остальное (прочие изображения, медиа, документы) → `not_jxl/`.
"""

from __future__ import annotations

import concurrent.futures as cf
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Iterable, Optional

from . import context, formats, fsutil, layout, metadata, naming, tools
from .convert import runner
from .errors import Interrupted
from .models import Options, Stats
from .runlog import LogSink

PHOTO_EXTS = formats.JPEG_SORT_PHOTO_EXTS
BUCKET_WITH_EXIF, BUCKET_WITHOUT_EXIF, BUCKET_NOT_JXL = layout.JPEG_SORT_BUCKETS
PROBE_TIMEOUT = 120.0


def _iter_files(root: Path, exts: Optional[set[str]] = None) -> list[Path]:
    """Рекурсивный обход папки пайплайна без корзин with_exif/without_exif/not_jxl."""
    return fsutil.iter_files(root, exts, exclude_dirs=layout.JPEG_SORT_BUCKETS)


def discover_jxl(root: Path) -> list[Path]:
    """`.jxl` для этапа восстановления JPEG (корзины не обходятся)."""
    return _iter_files(root, {"jxl"})


def discover_all(root: Path) -> list[Path]:
    """Все файлы для этапа раскладки (корзины не обходятся)."""
    return _iter_files(root)


def _needs_tools(files: list[Path]) -> set[str]:
    need: set[str] = set()
    for path in files:
        _stem, ext = naming.split_ext(path.name)
        low = ext.lower()
        if low == "jxl":
            need.add("djxl")  # восстановление JPEG и чтение EXIF из .jxl
        if low in PHOTO_EXTS:
            need.add("exiftool")  # EXIF у jpg/jpeg (в т.ч. восстановленных из .jxl)
    return need


def required_tools(root: Path, opts: Options,
                   files: Optional[list[Path]] = None) -> set[str]:
    sources = discover_all(root) if files is None else files
    return _needs_tools(sources)


# ---------------------------------------------------------------------------
# Этап 1: JPEG XL → JPEG (восстановление из битстрима)
# ---------------------------------------------------------------------------

def _restore_one(src: Path, opts: Options, log: LogSink) -> runner.Outcome:
    """Восстановить JPEG из `.jxl`: невосстановимый битстрим — штатный `skip`."""
    dst = src.with_suffix(".jpeg")

    def build(tmp: Path) -> list:
        # -J/--reconstruct_jpeg: только lossless-восстановление JPEG из
        # битстрима; если его нет — ошибка (код != 0), файл остаётся .jxl
        return ["djxl", "-J", str(src), str(tmp)]

    return runner.convert_one(src, dst, build, log, opts, preserve_mtime=True,
                              skip_on_failure="no-jpeg-reconstruction")


def run_restore(root: Path, opts: Options, log: LogSink) -> Stats:
    """Восстановить JPEG из битстрима `.jxl`; невосстановимые оставить как есть."""
    log.stage("Этап: JPEG XL → JPEG (восстановление из битстрима)")
    files = discover_jxl(root)
    if files:
        tools.require_tools(["djxl"])

    def worker(src: Path) -> runner.Outcome:
        return _restore_one(src, opts, log)

    stats = runner.run_stage(files, worker, opts, log)
    log.stat(f"JPEG XL → JPEG ({root.name})", stats)
    return stats


# ---------------------------------------------------------------------------
# Этап 2: раскладка по корзинам with_exif / without_exif / not_jxl
# ---------------------------------------------------------------------------

def _jxl_has_exif(src: Path, log: LogSink, out_dir: Optional[Path] = None) -> bool:
    """Есть ли EXIF в `.jxl`: djxl выгружает EXIF-блок в отдельный файл.

    exiftool без perl-модуля Brotli не читает EXIF из `.jxl` (метаданные
    сжаты), поэтому для `.jxl` используется `djxl --output_format exif`:
    при отсутствии EXIF файл получается пустым. `out_dir` позволяет
    переиспользовать один временный каталог для серии файлов.
    """
    own_dir = out_dir is None
    tmpdir = (Path(tempfile.mkdtemp(prefix=f"{fsutil.TMP_PREFIX}exif-"))
              if out_dir is None else out_dir)
    out = fsutil.temp_path_for(tmpdir / "meta.exif")
    try:
        res = tools.run_tool(
            ["djxl", str(src), str(out), "--output_format", "exif"],
            log=log, timeout=PROBE_TIMEOUT)
        if res.rc != 0:
            log.warn(f"Не удалось проверить EXIF в '{src}': {tools.tool_error('djxl', res)}")
            return False
        return out.exists() and out.stat().st_size > 0
    except Interrupted:
        raise
    except Exception as exc:
        log.warn(f"Не удалось проверить EXIF в '{src}': {exc}")
        return False
    finally:
        out.unlink(missing_ok=True)
        if own_dir:
            shutil.rmtree(tmpdir, ignore_errors=True)


def _jxl_exif_paths(files: list[Path], log: LogSink, opts: Options) -> set[str]:
    """Параллельно проверить EXIF у `.jxl` (один временный каталог на пачку)."""
    if not files:
        return set()
    tmpdir = Path(tempfile.mkdtemp(prefix=f"{fsutil.TMP_PREFIX}exif-"))
    workers = max(1, min(opts.effective_jobs(), len(files)))
    found: set[str] = set()
    lock = threading.Lock()

    def check(path: Path) -> None:
        if context.current().cancelled:
            raise Interrupted()
        if _jxl_has_exif(path, log, tmpdir):
            with lock:
                found.add(str(path))

    try:
        if workers <= 1:
            for path in files:
                check(path)
        else:
            executor = cf.ThreadPoolExecutor(max_workers=workers)
            try:
                list(executor.map(check, files))
            finally:
                executor.shutdown(wait=True, cancel_futures=True)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return found


def _collect_exif(files: list[Path], log: LogSink, opts: Options) -> set[str]:
    """Пути (str) фото с EXIF: `.jxl` — через djxl, `jpg`/`jpeg` — через exiftool."""
    has_exif: set[str] = set()
    plain_photos: list[Path] = []
    jxl_photos: list[Path] = []
    for path in files:
        _stem, ext = naming.split_ext(path.name)
        low = ext.lower()
        if low not in PHOTO_EXTS:
            continue
        if low == "jxl":
            jxl_photos.append(path)
        else:
            plain_photos.append(path)
    if jxl_photos:
        has_exif |= _jxl_exif_paths(jxl_photos, log, opts)
    if plain_photos:
        has_exif |= metadata.exif_present_batch(plain_photos, log)
    return has_exif


def bucket_for(path: Path, has_exif: bool) -> str:
    """Корзина для файла: фото (jpeg/jxl) по EXIF, всё остальное — not_jxl."""
    _stem, ext = naming.split_ext(path.name)
    if ext.lower() not in PHOTO_EXTS:
        return BUCKET_NOT_JXL
    return BUCKET_WITH_EXIF if has_exif else BUCKET_WITHOUT_EXIF


def _key(path: Path) -> str:
    return fsutil.path_key(path)


def _free_name(dst: Path, taken: set[str]) -> Path:
    """Свободное имя в корзине (без перезаписи): <stem>_001<ext>, …"""
    return fsutil.free_name(dst, taken)


def _rmdir_emptied(parents: Iterable[Path], root: Path, log: LogSink) -> None:
    """Удалить каталоги, опустевшие после переноса файлов (кроме корня и корзин).

    Затрагиваются только родительские каталоги перенесённых файлов (и их
    предки до корня): заранее созданные пользователем пустые папки остаются.
    """
    for directory in sorted(parents, key=lambda p: len(p.parts), reverse=True):
        current = directory
        while current != root and root in current.parents:
            if any(part in layout.JPEG_SORT_BUCKETS for part in current.relative_to(root).parts):
                break
            if fsutil.is_skip_dir(current.name):
                break
            try:
                if not current.is_dir() or any(current.iterdir()):
                    break
                current.rmdir()
                log.file_info(f"RMDIR '{current}'")
            except OSError:
                break
            current = current.parent


def run_sort(root: Path, opts: Options, log: LogSink) -> Stats:
    """Разложить файлы по with_exif / without_exif / not_jxl (рекурсивно, без корзин)."""
    log.stage("Этап: сортировка фото: with_exif / without_exif / not_jxl")
    stats = Stats()
    files = discover_all(root)
    if files:
        need = _needs_tools(files)
        if need:
            tools.require_tools(sorted(need))
    if not files:
        log.stat(f"Сортировка фото ({root.name})", stats)
        return stats

    has_exif = _collect_exif(files, log, opts)
    if not opts.dry_run:
        for bucket in layout.JPEG_SORT_BUCKETS:
            (root / bucket).mkdir(parents=True, exist_ok=True)

    taken: set[str] = set()
    counts: dict[str, int] = {bucket: 0 for bucket in layout.JPEG_SORT_BUCKETS}
    emptied: set[Path] = set()
    for src in files:
        if context.current().cancelled:
            raise Interrupted()
        bucket = bucket_for(src, str(src) in has_exif)
        dst = _free_name(root / bucket / src.name, taken)
        if dst.name != src.name:
            log.warn(f"Коллизия имени в '{bucket}': '{src.name}' -> '{dst.name}'")
        if opts.dry_run:
            log.info(f"PLAN '{src.name}' -> '{bucket}/{dst.name}' (dry-run)")
            taken.add(_key(dst))
            stats.ok += 1
            counts[bucket] += 1
            continue
        taken.add(_key(dst))
        try:
            try:
                naming.rename_no_clobber(src, dst)
            except FileExistsError:
                taken.discard(_key(dst))
                dst = _free_name(root / bucket / src.name, taken)
                taken.add(_key(dst))
                naming.rename_no_clobber(src, dst)
            stats.ok += 1
            counts[bucket] += 1
            emptied.add(src.parent)
            log.file_info(f"MOVED '{src}' -> '{dst}' ({bucket})")
        except Interrupted:
            raise
        except Exception as exc:
            taken.discard(_key(dst))
            stats.fail += 1
            log.error(f"FAILED '{src}': {exc}")

    if not opts.dry_run and not opts.keep_source and emptied:
        _rmdir_emptied(emptied, root, log)

    summary = ", ".join(f"{bucket}: {counts[bucket]}"
                        for bucket in layout.JPEG_SORT_BUCKETS)
    log.file_info(f"Корзины: {summary}")
    log.stat(f"Сортировка фото ({root.name})", stats)
    return stats
