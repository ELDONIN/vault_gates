"""Этап переименования в канонический формат."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from . import fsutil, metadata, naming, tools
from .errors import Interrupted, RenameError
from .models import Options, Stats

HARD_WARNINGS = {"from_mtime", "time_zero", "future", "too_old", "epoch",
                 "conflict", "invalid_date"}
NON_TRIGGER = {"from_exif", "collision_counter", "from_birthtime", "from_name"}

EPOCH_DATES = {datetime(1970, 1, 1).date(), datetime(1980, 1, 1).date()}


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


def plan_one(src: Path, opts: Options, log, exiftool_ok: bool) -> Optional[dict]:
    """Определить, что делать с файлом. None — файл не медиа/без расширения."""
    name = src.name
    stem, ext_raw = naming.split_ext(name)
    if not ext_raw:
        return None
    low = ext_raw.lower()
    if low not in naming.MEDIA_EXTS:
        return None
    if opts.prefix_protect and name.startswith(opts.prefix_protect):
        return {"action": "skip", "reason": "prefix", "dst": None, "date": None,
                "ms": None, "source": None, "warnings": []}

    ext_norm = naming.normalize_ext(ext_raw)
    canon = naming.parse_canonical(name)
    if canon:
        if canon["ext_normalized"]:
            return {"action": "skip", "reason": "canonical", "dst": None,
                    "date": canon["dt"], "ms": canon["ms"], "source": "canonical",
                    "warnings": []}
        base_part = name.rsplit(".", 1)[0]
        target = src.parent / f"{base_part}.{ext_norm}"
        return {"action": "rename", "reason": "ext", "dst": target,
                "date": canon["dt"], "ms": canon["ms"], "source": "canonical",
                "warnings": [], "ext": ext_norm}

    raw: dict[str, tuple[datetime, Optional[int]]] = {}
    warnings: list[str] = []
    if naming.is_image_ext(low) and exiftool_ok:
        ex = metadata.exif_guess(src, log)
        if ex:
            raw["exif"] = ex
    n_dt, n_ms, n_warn = naming.date_from_name(stem)
    warnings.extend(n_warn)
    if n_dt:
        raw["name"] = (n_dt, n_ms)
    fs_g = metadata.fs_guess(src, log)
    fs_warn: list[str] = []
    if fs_g:
        raw["fs"] = (fs_g.dt, fs_g.ms)
        fs_warn = list(fs_g.warnings)

    chosen_key = next((k for k in ("exif", "name", "fs") if k in raw), None)
    if chosen_key is None:
        return {"action": "skip", "reason": "no-date", "dst": None, "date": None,
                "ms": None, "source": None, "warnings": _dedupe(warnings)}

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
        mark = any(w not in NON_TRIGGER for w in warnings)

    return {"action": "rename", "reason": "date", "dst": None, "date": dt, "ms": ms,
            "source": chosen_key, "warnings": warnings, "mark": mark, "ext": ext_norm}


def resolve_target(src: Path, plan: dict, opts: Options) -> tuple[Optional[Path], Optional[int]]:
    """Подобрать свободное целевое имя (без перезаписи)."""
    if plan["reason"] == "ext":
        cand: Path = plan["dst"]
        if cand == src:
            return None, None
        if not cand.exists():
            return cand, None
        canon = naming.parse_canonical(src.name) or {}
        dt = plan["date"]
        ms = plan["ms"]
        mark = bool(canon.get("mark"))
        pos = "prefix" if canon.get("mark_at_prefix") else opts.mark_position
        ext_norm = canon.get("ext_norm") or naming.normalize_ext(naming.split_ext(src.name)[1])
        counter = (canon.get("counter") or 0) + 1
        while counter < 1_000_000:
            cand = src.parent / naming.format_name(dt, ms, mark, counter, ext_norm, pos)
            if cand != src and not cand.exists():
                return cand, counter
            counter += 1
        raise RenameError(f"Не удалось подобрать имя для '{src}'")

    counter: Optional[int] = None
    while counter is None or counter < 1_000_000:
        name = naming.format_name(plan["date"], plan["ms"], bool(plan.get("mark")),
                                  counter, plan["ext"], opts.mark_position)
        cand = src.parent / name
        if cand == src:
            return None, None
        if not cand.exists():
            return cand, counter
        counter = 1 if counter is None else counter + 1
    raise RenameError(f"Не удалось подобрать имя для '{src}'")

def run(root: Path, opts: Options, log) -> Stats:
    stats = Stats()
    log.stage(f"Этап переименования: {root.name}")
    exiftool_ok = tools.which("exiftool") is not None
    if not exiftool_ok:
        log.warn("exiftool не найден — EXIF-источник пропущен")

    files = fsutil.iter_files(root, naming.MEDIA_EXTS)
    total = len(files)
    for idx, src in enumerate(files, 1):
        if tools.CANCEL.is_set():
            raise Interrupted()
        log.progress(idx, total, src.name)
        try:
            plan = plan_one(src, opts, log, exiftool_ok)
            if plan is None:
                continue
            if plan["action"] == "skip":
                stats.skip += 1
                log.file_info(f"Пропуск: '{src}' ({plan.get('reason')})")
                if plan.get("reason") == "no-date":
                    log.warn(f"Нет даты для '{src.name}' — пропуск")
                log.manifest({"src": str(src), "dst": None,
                              "date": _fmt_date(plan.get("date")), "ms": plan.get("ms"),
                              "source": plan.get("source"),
                              "warnings": plan.get("warnings", []), "action": "skipped"})
                continue

            dst, counter = resolve_target(src, plan, opts)
            warnings = list(plan.get("warnings", []))
            if dst is None:
                stats.skip += 1
                log.file_info(f"Пропуск: '{src}' (имя не меняется)")
                log.manifest({"src": str(src), "dst": None,
                              "date": _fmt_date(plan.get("date")), "ms": plan.get("ms"),
                              "source": plan.get("source"), "warnings": warnings,
                              "action": "skipped"})
                continue
            if counter:
                warnings = _dedupe(warnings + ["collision_counter"])

            if opts.dry_run:
                log.info(f"[dry-run] '{src.name}' -> '{dst.name}'")
                stats.ok += 1
                continue

            naming.rename_no_clobber(src, dst)
            stats.ok += 1
            log.file_info(f"Renamed: '{src}' -> '{dst}'")
            log.manifest({"src": str(src), "dst": str(dst),
                          "date": _fmt_date(plan.get("date")), "ms": plan.get("ms"),
                          "source": plan.get("source"), "warnings": warnings,
                          "action": "renamed"})
        except Interrupted:
            raise
        except FileExistsError as exc:
            stats.fail += 1
            log.error(f"Не удалось переименовать '{src}': имя занято ({exc})")
            log.manifest({"src": str(src), "dst": None, "date": None, "ms": None,
                          "source": None, "warnings": [], "action": "failed"})
        except Exception as exc:
            stats.fail += 1
            log.error(f"Ошибка переименования '{src}': {exc}")
            log.manifest({"src": str(src), "dst": None, "date": None, "ms": None,
                          "source": None, "warnings": [], "action": "failed"})
    log.progress_done()
    log.stat(f"Переименование ({root.name})", stats)
    return stats

