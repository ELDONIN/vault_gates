"""Извлечение дат из EXIF (exiftool) и метаданных файловой системы."""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import naming, tools
from .models import DateGuess

_EXIF_FORMATS = ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S")

_EXIF_TAGS = [
    "-DateTimeOriginal", "-SubSecTimeOriginal",
    "-CreateDate", "-SubSecTimeDigitized", "-SubSecCreateDate",
    "-ModifyDate", "-SubSecTime", "-SubSecModifyDate",
]


def _parse_exif_dt(value) -> tuple[Optional[datetime], Optional[int]]:
    if not isinstance(value, str):
        return None, None
    text = value.strip()
    if not text:
        return None, None
    ms = None
    if "." in text:
        text, frac = text.split(".", 1)
        ms = naming.ms_from_subsec(frac)
    for fmt in _EXIF_FORMATS:
        try:
            return datetime.strptime(text[:19], fmt), ms
        except ValueError:
            continue
    return None, None


def _subsec_value(data: dict, keys: tuple[str, ...]) -> Optional[int]:
    for key in keys:
        if key not in data:
            continue
        val = data[key]
        if isinstance(val, str) and "." in val:
            val = val.rsplit(".", 1)[1]
        ms = naming.ms_from_subsec(val)
        if ms is not None:
            return ms
    return None


def exif_guess(path: Path, log=None) -> Optional[tuple[datetime, Optional[int]]]:
    """Дата из EXIF через exiftool -j -n. None, если exiftool нет или дат нет."""
    if tools.which("exiftool") is None:
        return None
    cmd = ["exiftool", "-j", "-n", "-q", "-q", *_EXIF_TAGS, "--", str(path)]
    try:
        res = tools.run_tool(cmd, log=log)
    except Exception:
        return None
    if res.rc != 0 or not res.stdout.strip():
        return None
    try:
        payload = json.loads(res.stdout)
        data = payload[0]
    except (ValueError, IndexError, TypeError):
        return None
    candidates = [
        ("DateTimeOriginal", ("SubSecTimeOriginal",)),
        ("CreateDate", ("SubSecCreateDate", "SubSecTimeDigitized")),
        ("ModifyDate", ("SubSecModifyDate", "SubSecTime")),
    ]
    for date_key, sub_keys in candidates:
        dt, ms = _parse_exif_dt(data.get(date_key))
        if dt is None:
            continue
        if ms is None:
            ms = _subsec_value(data, sub_keys)
        return dt, ms
    return None


_STAT_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?"
)


def _parse_stat_date(text: str) -> tuple[Optional[datetime], Optional[int]]:
    text = (text or "").strip()
    if not text or text.startswith("-"):
        return None, None
    m = _STAT_RE.match(text)
    if not m:
        return None, None
    try:
        dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                      int(m.group(4)), int(m.group(5)), int(m.group(6)))
    except ValueError:
        return None, None
    ms = naming.ms_from_subsec(m.group(7)) if m.group(7) else None
    return dt, ms


def _ms_first3(ns: int) -> Optional[int]:
    digits = f"{ns:09d}"[:3]
    val = int(digits)
    return val if val > 0 else None


def _birthtime_linux(path: Path, log=None) -> tuple[Optional[datetime], Optional[int]]:
    if tools.which("stat") is None:
        return None, None
    try:
        res = tools.run_tool(["stat", "-c", "%w", str(path)], log=log)
    except Exception:
        return None, None
    if res.rc != 0:
        return None, None
    return _parse_stat_date(res.stdout)


def fs_guess(path: Path, log=None) -> Optional[DateGuess]:
    """Дата по метаданным ФС: более ранняя из создания и изменения."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    m_sec, m_ns = divmod(st.st_mtime_ns, 1_000_000_000)
    try:
        mtime_dt = datetime.fromtimestamp(m_sec)
    except (OverflowError, OSError, ValueError):
        return None
    mtime = (mtime_dt, _ms_first3(m_ns))

    candidates: list[tuple[datetime, Optional[int], str]] = []
    birth: Optional[tuple[Optional[datetime], Optional[int]]] = None
    if sys.platform == "darwin":
        bt = getattr(st, "st_birthtime", None)
        if bt:
            bsec = int(bt)
            frac = bt - bsec
            bms = int(round(frac * 1000))
            if bms >= 1000:
                bms = 999
            try:
                birth = (datetime.fromtimestamp(bsec), bms or None)
            except (OverflowError, OSError, ValueError):
                birth = None
    elif sys.platform.startswith("linux"):
        birth = _birthtime_linux(path, log)

    if birth and birth[0] is not None:
        candidates.append((birth[0], birth[1], "from_birthtime"))
    candidates.append((mtime[0], mtime[1], "from_mtime"))

    dt, ms, warn = min(candidates, key=lambda item: (item[0], item[1] or 0))
    return DateGuess(dt=dt, ms=ms, source="fs", warnings=[warn])
