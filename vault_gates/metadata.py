"""Извлечение дат из EXIF (exiftool) и метаданных файловой системы."""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional, Sequence

from . import context, naming, tools
from .errors import Interrupted
from .models import DateGuess
from .runlog import LogSink

PROBE_TIMEOUT = 120.0
STAT_BATCH_SIZE = 200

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


_EXIF_CANDIDATES = [
    ("DateTimeOriginal", ("SubSecTimeOriginal",)),
    ("CreateDate", ("SubSecCreateDate", "SubSecTimeDigitized")),
    ("ModifyDate", ("SubSecModifyDate", "SubSecTime")),
]


def _date_from_payload(data: dict) -> Optional[tuple[datetime, Optional[int]]]:
    for date_key, sub_keys in _EXIF_CANDIDATES:
        dt, ms = _parse_exif_dt(data.get(date_key))
        if dt is None:
            continue
        if ms is None:
            ms = _subsec_value(data, sub_keys)
        return dt, ms
    return None


def exif_guess_batch(paths: Sequence[Path],
                     log: Optional[LogSink] = None
                     ) -> dict[str, tuple[datetime, Optional[int]]]:
    """Даты из EXIF для пачки файлов одним вызовом exiftool.

    Возвращает словарь {str(путь): (datetime, ms)} только для файлов,
    у которых удалось извлечь дату.
    """
    result: dict[str, tuple[datetime, Optional[int]]] = {}
    if not paths or tools.which("exiftool") is None:
        return result
    cmd = ["exiftool", "-j", "-n", "-q", "-q", *_EXIF_TAGS, "--",
           *[str(p) for p in paths]]
    try:
        res = tools.run_tool(cmd, log=log, timeout=PROBE_TIMEOUT)
    except Interrupted:
        raise
    except Exception:
        return result
    if not res.stdout.strip():
        return result
    try:
        payload = json.loads(res.stdout)
    except ValueError:
        return result
    if not isinstance(payload, list):
        return result
    by_key = {str(p): str(p) for p in paths}
    by_abspath = {os.path.abspath(str(p)): str(p) for p in paths}
    for item in payload:
        if not isinstance(item, dict):
            continue
        source = item.get("SourceFile")
        if not isinstance(source, str):
            continue
        key = by_key.get(source) or by_abspath.get(os.path.abspath(source))
        if key is None:
            continue
        found = _date_from_payload(item)
        if found is not None:
            result[key] = found
    return result


def exif_guess(path: Path, log: Optional[LogSink] = None
               ) -> Optional[tuple[datetime, Optional[int]]]:
    """Дата из EXIF через exiftool -j -n. None, если exiftool нет или дат нет."""
    return exif_guess_batch([path], log=log).get(str(path))


# Служебные ключи ответа exiftool -j (не теги EXIF)
_EXIF_PROBE_SERVICE_KEYS = {"SourceFile", "ExifToolVersion", "Warning", "Error"}


def exif_present_batch(paths: Sequence[Path], log: Optional[LogSink] = None) -> set[str]:
    """Пути (str) файлов, у которых exiftool видит EXIF-метаданные (`-EXIF:all`).

    Файлы без EXIF дают в ответе exiftool только `SourceFile`; наличие любого
    другого поля означает, что группа EXIF непуста. Отсутствие exiftool —
    пустое множество.
    """
    found: set[str] = set()
    if not paths or tools.which("exiftool") is None:
        return found
    for start in range(0, len(paths), STAT_BATCH_SIZE):
        if context.current().cancelled:
            raise Interrupted()
        chunk = paths[start:start + STAT_BATCH_SIZE]
        cmd = ["exiftool", "-j", "-q", "-q", "-EXIF:all", "--",
               *[str(p) for p in chunk]]
        try:
            res = tools.run_tool(cmd, log=log, timeout=PROBE_TIMEOUT)
        except Interrupted:
            raise
        except Exception as exc:
            # сбой одной пачки не должен отбрасывать остальные файлы:
            # пропускаем её и продолжаем проверку
            if log is not None:
                log.warn(f"Не удалось проверить EXIF у пачки файлов: {exc}")
            continue
        if not res.stdout.strip():
            continue
        try:
            payload = json.loads(res.stdout)
        except ValueError:
            continue
        if not isinstance(payload, list):
            continue
        by_key = {str(p): str(p) for p in chunk}
        by_abspath = {os.path.abspath(str(p)): str(p) for p in chunk}
        for item in payload:
            if not isinstance(item, dict):
                continue
            source = item.get("SourceFile")
            if not isinstance(source, str):
                continue
            key = by_key.get(source) or by_abspath.get(os.path.abspath(source))
            if key is None:
                continue
            if any(k not in _EXIF_PROBE_SERVICE_KEYS for k in item):
                found.add(key)
    return found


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


def _birthtime_linux(path: Path, log: Optional[LogSink] = None
                     ) -> tuple[Optional[datetime], Optional[int]]:
    if tools.which("stat") is None:
        return None, None
    try:
        res = tools.run_tool(["stat", "-c", "%w", str(path)], log=log,
                             timeout=PROBE_TIMEOUT)
    except Interrupted:
        raise
    except Exception:
        return None, None
    if res.rc != 0:
        return None, None
    return _parse_stat_date(res.stdout)


def _parse_birthtime_output(text: str) -> dict[str, tuple[datetime, Optional[int]]]:
    result: dict[str, tuple[datetime, Optional[int]]] = {}
    parts = (text or "").split("\0")
    # формат stat --printf: путь, значение, путь, значение, ... (плюс пустой хвост)
    for idx in range(0, len(parts) - 1, 2):
        path_text = parts[idx]
        stamp = parts[idx + 1]
        if not path_text:
            continue
        dt, ms = _parse_stat_date(stamp)
        if dt is not None:
            result[path_text] = (dt, ms)
    return result


def birthtime_batch(paths: Sequence[Path], log: Optional[LogSink] = None
                    ) -> Optional[dict[str, tuple[datetime, Optional[int]]]]:
    """Время создания (birthtime) пачкой одним вызовом GNU stat.

    Возвращает {str(путь): (datetime, ms)} либо None, если batch-режим
    недоступен (не Linux / нет GNU stat / ошибка вызова) — тогда вызывающий
    код использует по-файловый fallback.
    """
    if not paths:
        return {}
    if sys.platform != "linux" or tools.which("stat") is None:
        return None
    result: dict[str, tuple[datetime, Optional[int]]] = {}
    for start in range(0, len(paths), STAT_BATCH_SIZE):
        if context.current().cancelled:
            raise Interrupted()
        chunk = paths[start:start + STAT_BATCH_SIZE]
        # важно: в аргументе — литеральные "\0" (GNU stat сам печатает NUL),
        # реальный NUL-байт в argv недопустим
        cmd = ["stat", r"--printf=%n\0%w\0", "--", *[str(p) for p in chunk]]
        try:
            res = tools.run_tool(cmd, log=log, timeout=PROBE_TIMEOUT)
        except Interrupted:
            raise
        except Exception:
            return None
        if res.rc != 0:
            return None
        result.update(_parse_birthtime_output(res.stdout))
    return result


def fs_guess(path: Path, log: Optional[LogSink] = None,
             birth_map: Optional[dict[str, tuple[datetime, Optional[int]]]] = None
             ) -> Optional[DateGuess]:
    """Дата по метаданным ФС: более ранняя из создания и изменения.

    birth_map — заранее полученные batched birthtime-значения; если задан,
    по-файловый вызов stat не делается (None — определить как обычно).
    """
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
    if birth_map is not None:
        found = birth_map.get(str(path))
        if found is not None:
            birth = (found[0], found[1])
    elif sys.platform == "darwin":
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
