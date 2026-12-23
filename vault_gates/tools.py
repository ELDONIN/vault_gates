"""Запуск внешних утилит и проверка их наличия."""

from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Optional, Sequence

from . import context
from .errors import Interrupted, ToolMissingError
from .runlog import LogSink

TOOL_HINTS = {
    "exiftool": "perl-image-exiftool",
    "cjxl": "libjxl",
    "djxl": "libjxl",
    "jxlinfo": "libjxl",
    "cwebp": "libwebp-utils",
    "dwebp": "libwebp-utils",
    "ffmpeg": "ffmpeg",
    "ffprobe": "ffmpeg",
    "magick": "imagemagick",
    "img2pdf": "img2pdf",
    "stat": "coreutils",
}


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


def tool_error(name: str, res: ToolResult) -> str:
    """Человекочитаемое описание сбоя внешней утилиты."""
    tail_text = tail(res.stderr) or tail(res.stdout)
    msg = f"{name} завершился с кодом {res.rc}"
    if tail_text:
        msg += f":\n{tail_text}"
    return msg


def run_tool(cmd: Sequence[object], log: Optional[LogSink] = None,
             timeout: Optional[float] = None) -> ToolResult:
    ctx = context.current()
    if ctx.cancelled:
        raise Interrupted()
    slots = ctx.acquire_slot()
    try:
        return _run_tool_unlocked(ctx, cmd, log=log, timeout=timeout)
    finally:
        slots.release()


def _run_tool_unlocked(ctx: context.RunContext, cmd: Sequence[object],
                       log: Optional[LogSink] = None,
                       timeout: Optional[float] = None) -> ToolResult:
    argv = [str(c) for c in cmd]
    t0 = time.perf_counter()
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise ToolMissingError(f"Не найдена утилита '{argv[0]}' ({package_hint(argv[0])})") from exc

    ctx.register_process(proc)
    if ctx.cancelled:
        # сигнал пришёл между Popen и регистрацией процесса
        try:
            proc.terminate()
        except OSError:
            pass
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
        ctx.unregister_process(proc)

    res = ToolResult(rc=rc, stdout=stdout or "", stderr=stderr or "",
                     sec=round(time.perf_counter() - t0, 3), cmd=argv)
    if log is not None:
        log.tool(res)
    if ctx.cancelled:
        raise Interrupted()
    return res
