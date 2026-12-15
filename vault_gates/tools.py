"""Запуск внешних утилит и проверка их наличия."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Optional, Sequence

from .errors import Interrupted, ToolMissingError

TOOL_HINTS = {
    "exiftool": "perl-image-exiftool",
    "cjxl": "libjxl",
    "djxl": "libjxl",
    "cwebp": "libwebp",
    "dwebp": "libwebp",
    "ffmpeg": "ffmpeg",
    "ffprobe": "ffmpeg",
    "magick": "imagemagick",
    "img2pdf": "img2pdf",
    "stat": "coreutils",
}

CANCEL = threading.Event()
_ACTIVE: set[subprocess.Popen] = set()
_LOCK = threading.Lock()


def reset_cancel() -> None:
    CANCEL.clear()


def request_cancel() -> None:
    CANCEL.set()
    with _LOCK:
        procs = list(_ACTIVE)
    for proc in procs:
        try:
            proc.terminate()
        except OSError:
            pass


def package_hint(tool: str) -> str:
    pkg = TOOL_HINTS.get(tool, tool)
    return f"pacman -S {pkg}"


def which(name: str) -> Optional[str]:
    return shutil.which(name)


def require_tools(names: Sequence[str]) -> None:
    missing = [n for n in names if not which(n)]
    if missing:
        parts = [f"{n} ({package_hint(n)})" for n in missing]
        raise ToolMissingError("Не найдены утилиты: " + ", ".join(parts))


@dataclass
class ToolResult:
    rc: int
    stdout: str
    stderr: str
    sec: float
    cmd: list[str]


def tail(text: str, lines: int = 10) -> str:
    """Последние строки вывода для показа в ошибке."""
    rows = [r for r in (text or "").strip().splitlines() if r.strip()]
    return "\n".join(rows[-lines:])


def run_tool(cmd: Sequence[object], log=None, timeout: Optional[float] = None) -> ToolResult:
    if CANCEL.is_set():
        raise Interrupted()
    argv = [str(c) for c in cmd]
    t0 = time.perf_counter()
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except FileNotFoundError as exc:
        raise ToolMissingError(f"Не найдена утилита '{argv[0]}' ({package_hint(argv[0])})") from exc

    with _LOCK:
        _ACTIVE.add(proc)
    try:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
            rc = -9
        else:
            rc = proc.returncode if proc.returncode is not None else -1
    finally:
        with _LOCK:
            _ACTIVE.discard(proc)

    res = ToolResult(rc=rc, stdout=stdout or "", stderr=stderr or "",
                     sec=round(time.perf_counter() - t0, 3), cmd=argv)
    if log is not None:
        log.tool(res)
    if CANCEL.is_set():
        raise Interrupted()
    return res
