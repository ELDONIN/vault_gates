"""Этап переименования в канонический формат."""

from __future__ import annotations

import concurrent.futures as cf
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from . import context, fsutil, metadata, naming, tools
from .errors import Interrupted, RenameError
from .report import reason_text
from .models import Options, Stats
from .runlog import LogSink

HARD_WARNINGS = {"from_mtime", "time_zero", "future", "too_old", "epoch",
                 "conflict", "invalid_date"}
INFO_WARNINGS = {"from_exif", "collision_counter"}

EPOCH_DATES = {datetime(1970, 1, 1).date(), datetime(1980, 1, 1).date()}
EXIF_BATCH_SIZE = 100


@dataclass
class Plan:
    """План обработки одного файла на этапе переименования."""

    action: str  # "rename" | "skip"
    reason: str  # prefix | canonical | ext | no-date | date
    dst: Optional[Path] = None
    date: Optional[datetime] = None
    ms: Optional[int] = None
    source: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    mark: bool = False
    ext: Optional[str] = None


def _dedupe(items: list[str]) -> list[str]:
    seen = set()
    out = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _fmt_date(dt: Optional[datetime]) -> Optional[str]:
    return dt.strftime("%Y-%m-%d_%H:%M:%S") if dt else None


def plan_one(src: Path, opts: Options, log: LogSink, exiftool_ok: bool,
             exif_map: Optional[dict[str, tuple[datetime, Optional[int]]]] = None,
             birth_map: Optional[dict[str, tuple[datetime, Optional[int]]]] = None
             ) -> Optional[Plan]:
    """Определить, что делать с файлом. None — файл не медиа/без расширения."""
    name = src.name
    stem, ext_raw = naming.split_ext(name)
    if not ext_raw:
        return None
    low = ext_raw.lower()
    if low not in naming.MEDIA_EXTS:
        return None
    if opts.prefix_protect and name.startswith(opts.prefix_protect):
        return Plan(action="skip", reason="prefix")

    ext_norm = naming.normalize_ext(ext_raw)
    canon = naming.parse_canonical(name)
    if canon:
        if canon["ext_normalized"]:
            return Plan(action="skip", reason="canonical",
                        date=canon["dt"], ms=canon["ms"], source="canonical")
        base_part = name.rsplit(".", 1)[0]
        target = src.parent / f"{base_part}.{ext_norm}"
        return Plan(action="rename", reason="ext", dst=target,
                    date=canon["dt"], ms=canon["ms"], source="canonical",
                    ext=ext_norm)

    raw: dict[str, tuple[datetime, Optional[int]]] = {}
    warnings: list[str] = []
    if naming.is_image_ext(low) and exiftool_ok:
        if exif_map is not None:
            ex = exif_map.get(str(src))
        else:
            ex = metadata.exif_guess(src, log)
        if ex:
            raw["exif"] = ex
    n_dt, n_ms, n_warn = naming.date_from_name(stem)
    warnings.extend(n_warn)
    if n_dt:
        raw["name"] = (n_dt, n_ms)

    chosen_key: Optional[str] = next((k for k in ("exif", "name") if k in raw), None)
    fs_warn: list[str] = []
    if chosen_key is None:
        # ФС — только резервный источник: для обнаружения конфликтов
        # используются exif и name, а warnings ФС нужны лишь когда дата взята из ФС.
        fs_g = metadata.fs_guess(src, log, birth_map=birth_map)
        if fs_g:
            raw["fs"] = (fs_g.dt, fs_g.ms)
            fs_warn = list(fs_g.warnings)
            chosen_key = "fs"
    if chosen_key is None:
        return Plan(action="skip", reason="no-date", warnings=_dedupe(warnings))

    dt, ms = raw[chosen_key]
    if chosen_key == "exif":
        warnings.append("from_exif")
    elif chosen_key == "name":
        warnings.append("from_name")
    else:
        warnings.extend(fs_warn or ["from_mtime"])

    content_dts = [raw[k][0] for k in ("exif", "name") if k in raw]
    if len(content_dts) >= 2 and (max(content_dts) - min(content_dts)) > timedelta(hours=24):
        warnings.append("conflict")
    if dt.hour == 0 and dt.minute == 0 and dt.second == 0:
        warnings.append("time_zero")
    if dt > datetime.now() + timedelta(hours=opts.future_skew_hours):
        warnings.append("future")
    if dt < opts.min_date:
        warnings.append("too_old")
    if dt.date() in EPOCH_DATES:
        warnings.append("epoch")
    warnings = _dedupe(warnings)

    if opts.mark_policy == "never":
        mark = False
    elif opts.mark_policy == "low":
        mark = any(w in HARD_WARNINGS for w in warnings)
    else:
        mark = any(w not in INFO_WARNINGS for w in warnings)

    return Plan(action="rename", reason="date", date=dt, ms=ms,
                source=chosen_key, warnings=warnings, mark=mark, ext=ext_norm)


def _is_free(cand: Path, src: Path, taken: Optional[set[str]]) -> bool:
    if cand == src:
        return False
    if taken is not None and cand.name in taken:
        return False
    return not cand.exists()


def resolve_target(src: Path, plan: Plan, opts: Options,
                   taken: Optional[set[str]] = None) -> tuple[Optional[Path], Optional[int]]:
    """Подобрать свободное целевое имя (без перезаписи).

    taken — кеш имён каталога (обновляется вызывающим кодом), чтобы не
    перечислять каталог для каждого кандидата.
    """
    if plan.date is None:
        raise RenameError(f"Не удалось подобрать имя для '{src}': нет даты в плане")
    if plan.reason == "ext":
        cand: Optional[Path] = plan.dst
        if cand is None:
            raise RenameError(f"Не удалось подобрать имя для '{src}': нет цели в плане")
        if cand == src:
            return None, None
        if _is_free(cand, src, taken):
            return cand, None
        canon = naming.parse_canonical(src.name) or {}
        dt = plan.date
        ms = plan.ms
        mark = bool(canon.get("mark"))
        pos = "prefix" if canon.get("mark_at_prefix") else opts.mark_position
        ext_norm = canon.get("ext_norm") or naming.normalize_ext(naming.split_ext(src.name)[1])
        next_cnt = (canon.get("counter") or 0) + 1
        while next_cnt < 1_000_000:
            cand = src.parent / naming.format_name(dt, ms, mark, next_cnt, ext_norm, pos)
            if _is_free(cand, src, taken):
                return cand, next_cnt
            next_cnt += 1
        raise RenameError(f"Не удалось подобрать имя для '{src}'")

    ext = plan.ext or naming.normalize_ext(naming.split_ext(src.name)[1])
    counter: Optional[int] = None
    while counter is None or counter < 1_000_000:
        name = naming.format_name(plan.date, plan.ms, plan.mark,
                                  counter, ext, opts.mark_position)
        cand = src.parent / name
        if cand == src:
            return None, None
        if _is_free(cand, src, taken):
            return cand, counter
        counter = 1 if counter is None else counter + 1
    raise RenameError(f"Не удалось подобрать имя для '{src}'")


def _wants_exif(src: Path, opts: Options) -> bool:
    """Нужно ли запрашивать EXIF для файла (изображение, не каноническое, не ns_)."""
    name = src.name
    _stem, ext_raw = naming.split_ext(name)
    if not ext_raw or ext_raw.lower() not in naming.IMAGE_EXTS:
        return False
    if opts.prefix_protect and name.startswith(opts.prefix_protect):
        return False
    return naming.parse_canonical(name) is None


def _wants_fs(src: Path, opts: Options, exiftool_ok: bool,
              exif_map: dict[str, tuple[datetime, Optional[int]]]) -> bool:
    """Понадобится ли ФС-источник (нет EXIF и нет даты в имени)."""
    name = src.name
    stem, ext_raw = naming.split_ext(name)
    if not ext_raw or ext_raw.lower() not in naming.MEDIA_EXTS:
        return False
    if opts.prefix_protect and name.startswith(opts.prefix_protect):
        return False
    if naming.parse_canonical(name):
        return False
    low = ext_raw.lower()
    if naming.is_image_ext(low) and exiftool_ok and str(src) in exif_map:
        return False
    if naming.date_from_name(stem)[0] is not None:
        return False
    return True


def _collect_exif(files: list[Path], opts: Options,
                  log: LogSink) -> dict[str, tuple[datetime, Optional[int]]]:
    """EXIF-даты пачками: один вызов exiftool на пачку изображений."""
    candidates = [p for p in files if _wants_exif(p, opts)]
    result: dict[str, tuple[datetime, Optional[int]]] = {}
    for start in range(0, len(candidates), EXIF_BATCH_SIZE):
        if context.current().cancelled:
            raise Interrupted()
        chunk = candidates[start:start + EXIF_BATCH_SIZE]
        result.update(metadata.exif_guess_batch(chunk, log))
    return result


def _plan_safe(src: Path, opts: Options, log: LogSink, exiftool_ok: bool,
               exif_map: dict, birth_map: Optional[dict]
               ) -> tuple[Optional[Plan], Optional[str]]:
    try:
        return plan_one(src, opts, log, exiftool_ok, exif_map, birth_map), None
    except Interrupted:
        raise
    except Exception as exc:
        return None, str(exc)


def _plan_all(files: list[Path], opts: Options, log: LogSink, exiftool_ok: bool,
              exif_map: dict, birth_map: Optional[dict]
              ) -> list[tuple[Optional[Plan], Optional[str]]]:
    """Параллельно вычислить планы переименования (без изменения файлов)."""
    if not files:
        return []
    total = len(files)
    workers = max(1, min(opts.effective_jobs(), total))
    done = 0
    lock = threading.Lock()

    def work(src: Path) -> tuple[Optional[Plan], Optional[str]]:
        nonlocal done
        if context.current().cancelled:
            raise Interrupted()
        result = _plan_safe(src, opts, log, exiftool_ok, exif_map, birth_map)
        with lock:
            done += 1
            log.progress(done, total, src.name)
        return result

    try:
        if workers <= 1:
            plans = [work(src) for src in files]
        else:
            executor = cf.ThreadPoolExecutor(max_workers=workers)
            try:
                plans = list(executor.map(work, files))
            finally:
                executor.shutdown(wait=True, cancel_futures=True)
    finally:
        log.progress_done()
    return plans


def run(root: Path, opts: Options, log: LogSink) -> Stats:
    stats = Stats()
    log.stage(f"Этап переименования: {root.name}")
    exiftool_ok = tools.which("exiftool") is not None
    if not exiftool_ok:
        log.warn("exiftool не найден — EXIF-источник пропущен")

    files = fsutil.iter_files(root, naming.MEDIA_EXTS)
    dir_names: dict[Path, set[str]] = {}

    def names_in(directory: Path) -> set[str]:
        cached = dir_names.get(directory)
        if cached is None:
            try:
                cached = {p.name for p in directory.iterdir()}
            except OSError:
                cached = set()
            dir_names[directory] = cached
        return cached

    def remember_rename(src: Path, dst: Path) -> None:
        names = names_in(src.parent)
        names.discard(src.name)
        names.add(dst.name)

    exif_map = _collect_exif(files, opts, log) if (exiftool_ok and files) else {}
    fs_candidates = ([p for p in files if _wants_fs(p, opts, exiftool_ok, exif_map)]
                     if files else [])
    birth_map = metadata.birthtime_batch(fs_candidates, log) if fs_candidates else None
    plans = _plan_all(files, opts, log, exiftool_ok, exif_map, birth_map)

    for src, (plan, plan_error) in zip(files, plans):
        if context.current().cancelled:
            raise Interrupted()
        if plan_error is not None:
            stats.fail += 1
            log.error(f"FAILED '{src}': ошибка планирования: {plan_error}")
            log.manifest({"src": str(src), "dst": None, "date": None, "ms": None,
                          "source": None, "warnings": [], "action": "failed"})
            continue
        try:
            if plan is None:
                continue
            if plan.action == "skip":
                stats.skip += 1
                log.file_info(f"SKIPPED '{src}' ({reason_text(plan.reason)})")
                if plan.reason == "no-date":
                    log.warn(f"Нет даты для '{src.name}' — пропуск")
                log.manifest({"src": str(src), "dst": None,
                              "date": _fmt_date(plan.date), "ms": plan.ms,
                              "source": plan.source,
                              "warnings": plan.warnings, "action": "skipped"})
                continue

            dst, counter = resolve_target(src, plan, opts, names_in(src.parent))
            warnings = list(plan.warnings)
            if dst is None:
                stats.skip += 1
                log.file_info(f"SKIPPED '{src}' (имя не меняется)")
                log.manifest({"src": str(src), "dst": None,
                              "date": _fmt_date(plan.date), "ms": plan.ms,
                              "source": plan.source, "warnings": warnings,
                              "action": "skipped"})
                continue
            if counter:
                warnings = _dedupe(warnings + ["collision_counter"])

            if opts.dry_run:
                log.info(f"PLAN '{src.name}' -> '{dst.name}' (dry-run)")
                remember_rename(src, dst)
                stats.ok += 1
                continue

            try:
                naming.rename_no_clobber(src, dst)
            except FileExistsError:
                # цель заняли извне — обновляем кеш каталога и подбираем имя заново
                dir_names.pop(src.parent, None)
                dst, counter = resolve_target(src, plan, opts, names_in(src.parent))
                if dst is None:
                    stats.skip += 1
                    log.file_info(f"SKIPPED '{src}' (имя не меняется)")
                    log.manifest({"src": str(src), "dst": None,
                                  "date": _fmt_date(plan.date), "ms": plan.ms,
                                  "source": plan.source, "warnings": warnings,
                                  "action": "skipped"})
                    continue
                if counter:
                    warnings = _dedupe(warnings + ["collision_counter"])
                naming.rename_no_clobber(src, dst)
            remember_rename(src, dst)
            stats.ok += 1
            log.file_info(f"RENAMED '{src}' -> '{dst}'")
            log.manifest({"src": str(src), "dst": str(dst),
                          "date": _fmt_date(plan.date), "ms": plan.ms,
                          "source": plan.source, "warnings": warnings,
                          "action": "renamed"})
        except Interrupted:
            raise
        except FileExistsError as exc:
            dir_names.pop(src.parent, None)
            stats.fail += 1
            log.error(f"FAILED '{src}': имя занято ({exc})")
            log.manifest({"src": str(src), "dst": None, "date": None, "ms": None,
                          "source": None, "warnings": [], "action": "failed"})
        except Exception as exc:
            stats.fail += 1
            log.error(f"FAILED '{src}': {exc}")
            log.manifest({"src": str(src), "dst": None, "date": None, "ms": None,
                          "source": None, "warnings": [], "action": "failed"})
    log.stat(f"Переименование ({root.name})", stats)
    return stats

