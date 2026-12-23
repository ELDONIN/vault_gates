"""Канонический формат имён, шаблоны, нормализация расширений, коллизии."""

from __future__ import annotations

import errno
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import formats

IMAGE_EXTS = formats.IMAGE_EXTS
VIDEO_EXTS = formats.VIDEO_EXTS
AUDIO_EXTS = formats.AUDIO_EXTS
MEDIA_EXTS = formats.MEDIA_EXTS

EXT_ALIASES = {"jpg": "jpeg", "tif": "tiff"}


def split_ext(name: str) -> tuple[str, str]:
    """Имя -> (stem, ext без точки). Пустое расширение, если его нет."""
    stem, ext = os.path.splitext(name)
    if not ext or ext == ".":
        return name, ""
    return stem, ext[1:]


def normalize_ext(ext: str) -> str:
    e = ext.lower()
    return EXT_ALIASES.get(e, e)


def is_media_ext(ext: str) -> bool:
    return ext.lower() in MEDIA_EXTS


def is_image_ext(ext: str) -> bool:
    return ext.lower() in IMAGE_EXTS


# ---------------------------------------------------------------------------
# Канонический формат: YYYY-MM-DD_HH.MM.SS[.mmm][~][_NNN].ext
# ---------------------------------------------------------------------------

_CANON_RE = re.compile(
    r"^(?P<prefixmark>~)?"
    r"(?P<base>\d{4}-\d{2}-\d{2}_\d{2}\.\d{2}\.\d{2})"
    r"(?:\.(?P<ms>\d{3}))?"
    r"(?P<mark>~)?"
    r"(?:_(?P<counter>\d{3,}))?"
    r"\.(?P<ext>[^.]+)$"
)


def parse_canonical(name: str) -> Optional[dict]:
    m = _CANON_RE.match(name)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group("base"), "%Y-%m-%d_%H.%M.%S")
    except ValueError:
        return None
    ext_raw = m.group("ext")
    return {
        "dt": dt,
        "ms": int(m.group("ms")) if m.group("ms") else None,
        "mark": bool(m.group("prefixmark") or m.group("mark")),
        "mark_at_prefix": bool(m.group("prefixmark")),
        "counter": int(m.group("counter")) if m.group("counter") else None,
        "ext_raw": ext_raw,
        "ext_norm": normalize_ext(ext_raw),
        "ext_normalized": ext_raw == normalize_ext(ext_raw),
    }


def format_name(dt: datetime, ms: Optional[int], mark: bool,
                counter: Optional[int], ext: str,
                mark_position: str = "suffix") -> str:
    base = dt.strftime("%Y-%m-%d_%H.%M.%S")
    out = []
    if mark and mark_position == "prefix":
        out.append("~")
    out.append(base)
    if ms:
        out.append(f".{ms:03d}")
    if mark and mark_position != "prefix":
        out.append("~")
    if counter:
        out.append(f"_{counter:03d}" if counter < 1000 else f"_{counter}")
    out.append("." + normalize_ext(ext))
    return "".join(out)


def ms_from_name_digits(s: Optional[str]) -> Optional[int]:
    if not s:
        return None
    digits = "".join(ch for ch in str(s) if ch.isdigit())
    if not digits:
        return None
    val = int(digits[:3])
    return val if val > 0 else None


def ms_from_subsec(value) -> Optional[int]:
    """Доли секунды EXIF: '1' -> 100 мс, '12' -> 120 мс, '045' -> 45 мс."""
    if value is None:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    if not digits:
        return None
    padded = (digits + "000")[:3]
    val = int(padded)
    return val if val > 0 else None


def _dt(y, mo, d, h, mi, s) -> datetime:
    return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s))


def _from_ymd_date(ymd: str, hh: str, mm: str, ss: str) -> datetime:
    return _dt(ymd[0:4], ymd[5:7], ymd[8:10], hh, mm, ss)


def _from_compact(ymd: str, hms: str) -> datetime:
    return _dt(ymd[0:4], ymd[4:6], ymd[6:8], hms[0:2], hms[2:4], hms[4:6])


def _screenshot_compact(g) -> tuple[datetime, Optional[int]]:
    return _from_compact(g[0], g[1]), None


def _ymd_dash_time(g) -> tuple[datetime, Optional[int]]:
    return _from_ymd_date(g[0], g[1], g[2], g[3]), None


def _img_vid_ms(g) -> tuple[datetime, Optional[int]]:
    return _from_compact(g[0], g[1]), ms_from_name_digits(g[2])


def _img_vid_basic(g) -> tuple[datetime, Optional[int]]:
    return _from_compact(g[0], g[1]), None


def _compact_dash_time(g) -> tuple[datetime, Optional[int]]:
    return _from_compact(g[0], g[1] + g[2] + g[3]), None


def _title_dash(g) -> tuple[datetime, Optional[int]]:
    return _from_ymd_date(g[0], g[1], g[2], g[3]), None


def _datetime_colons(g) -> tuple[datetime, Optional[int]]:
    return _from_ymd_date(g[0], g[1], g[2], g[3]), ms_from_name_digits(g[4])


def _parts6(g) -> tuple[datetime, Optional[int]]:
    return _dt(*g[:6]), None


_TEMPLATES: list[tuple[re.Pattern, Callable]] = [
    (re.compile(r"^Снимок экрана (\d{4})-(\d{2})-(\d{2}) (\d{2})(\d{2})(\d{2})"), _parts6),
    (re.compile(r"^Снимок экрана_(\d{8})_(\d{6})"), _screenshot_compact),
    (re.compile(r"^Снимок экрана (\d{4}-\d{2}-\d{2}) (\d{2})-(\d{2})-(\d{2})"), _ymd_dash_time),
    (re.compile(r"^Capture (\d{4}-\d{2}-\d{2}) (\d{2})_(\d{2})_(\d{2})"), _ymd_dash_time),
    (re.compile(r"^Capture_(\d{4}-\d{2}-\d{2})_(\d{2})_(\d{2})_(\d{2})"), _ymd_dash_time),
    (re.compile(r"^Screenshot(\d{8})-(\d{6})"), _screenshot_compact),
    (re.compile(r"^Screenshot (\d{8}) (\d{6})"), _screenshot_compact),
    (re.compile(r"^Screenshot_(\d{8})_(\d{6})"), _screenshot_compact),
    (re.compile(r"^(?:IMG|VID)_(\d{8})_(\d{6})_(\d{1,3})$"), _img_vid_ms),
    (re.compile(r"^(?:IMG|VID)_(\d{8})_(\d{6})"), _img_vid_basic),
    (re.compile(r"^(?:IMG|VID)_(\d{8})_(\d{2})-(\d{2})-(\d{2})"), _compact_dash_time),
    (re.compile(r"^(?:IMG|VID)_(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})"), _title_dash),
    (re.compile(r"^(?i:photo|video)_(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})"), _ymd_dash_time),
    (re.compile(r"^(?i:photo|video)_(\d{4}-\d{2}-\d{2})-(\d{2})(\d{2})(\d{2})"), _title_dash),
    (re.compile(r"^(\d{4}-\d{2}-\d{2})_(\d{2}):(\d{2}):(\d{2})(?:_(\d{1,3}))?$"), _datetime_colons),
]


def date_from_name(stem: str) -> tuple[Optional[datetime], Optional[int], list[str]]:
    """Извлечь дату из имени файла (без расширения).

    Возвращает (datetime|None, ms|None, warnings).
    """
    warnings: list[str] = []
    for regex, extractor in _TEMPLATES:
        m = regex.search(stem)
        if not m:
            continue
        try:
            dt, ms = extractor(m.groups())
        except (ValueError, OverflowError):
            warnings.append("invalid_date")
            continue
        return dt, ms, warnings
    return None, None, warnings


# ---------------------------------------------------------------------------
# Безопасное переименование без перезаписи
# ---------------------------------------------------------------------------

def rename_no_clobber(src: Path, dst: Path) -> None:
    """Переименовать src -> dst, никогда не перезаписывая существующий файл.

    Бросает FileExistsError, если целевое имя занято.
    """
    if dst.exists():
        raise FileExistsError(errno.EEXIST, "File exists", str(dst))
    try:
        os.link(src, dst)
    except FileExistsError:
        raise
    except OSError:
        # hardlink недоступен (например, разные ФС): резервируем имя
        # эксклюзивным созданием и атомарно подменяем заготовку (без TOCTOU
        # «проверка exists → os.rename», который может перезаписать цель)
        try:
            fd = os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            raise FileExistsError(errno.EEXIST, "File exists", str(dst)) from None
        os.close(fd)
        try:
            os.replace(src, dst)
        except OSError:
            try:
                os.unlink(dst)
            except OSError:
                pass
            raise
        return
    try:
        os.unlink(src)
    except OSError:
        try:
            os.unlink(dst)
        finally:
            raise

