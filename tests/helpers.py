"""Общие помощники тестов."""

from __future__ import annotations

import contextlib
import io
import shutil
import struct
import subprocess
from pathlib import Path

from vault_gates.console import Console
from vault_gates.runlog import RunLog


def make_log(tmp: Path, name: str = "test", manifest: bool = True) -> RunLog:
    log_dir = tmp / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = log_dir / f"{name}.jsonl" if manifest else None
    return RunLog(log_dir / f"{name}.log", Console(no_color=True, table_style="plain"),
                  manifest_path=manifest_path)


def which(name: str) -> bool:
    return shutil.which(name) is not None


def run_cli(root: Path, argv: list[str]) -> tuple[int, str, str]:
    """Запустить CLI с перехватом stdout/stderr: (код возврата, stdout, stderr)."""
    from vault_gates.cli import cli_main
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli_main(root, argv)
    return rc, out.getvalue(), err.getvalue()


def run_cmd(cmd: list[str]) -> None:
    res = subprocess.run([str(c) for c in cmd], capture_output=True, text=True)
    if res.returncode != 0:
        raise AssertionError(f"command failed: {cmd}\n{res.stderr}")


def make_image(path: Path, size: str = "64x48") -> None:
    """Создать маленькое изображение через ffmpeg (формат по расширению)."""
    run_cmd(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"color=c=red:s={size}", "-frames:v", "1", str(path)])


def make_apng(path: Path) -> None:
    run_cmd(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=32x24:rate=5:duration=0.4",
             "-c:v", "apng", "-f", "apng", str(path)])


def make_audio(path: Path, duration: float = 0.3) -> None:
    run_cmd(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
             "-c:a", "pcm_s16le", str(path)])


def make_ultra_hdr(path: Path, width: int = 64, height: int = 48) -> None:
    """Ultra HDR JPEG (SDR-кадр + карта усиления) через ultrahdr_app."""
    raw = path.with_suffix(".raw")
    buf = bytearray()
    for y in range(height):
        for x in range(width):
            r = (x * 1023) // max(1, width - 1)
            g = (y * 1023) // max(1, height - 1)
            b = 512
            a = 3
            value = (r & 0x3FF) | ((g & 0x3FF) << 10) | ((b & 0x3FF) << 20) | ((a & 3) << 30)
            buf += struct.pack("<I", value)
    raw.write_bytes(bytes(buf))
    try:
        run_cmd(["ultrahdr_app", "-m", "0", "-p", str(raw),
                 "-w", str(width), "-h", str(height),
                 "-a", "5", "-C", "1", "-t", "2", "-q", "95", "-z", str(path)])
    finally:
        raw.unlink(missing_ok=True)


def make_hdr_jxl(path: Path, width: int = 32, height: int = 24) -> None:
    """HDR-JXL (10 бит, Rec.2100 PQ): 16-бит PNG → cjxl с Rec2100PQ."""
    png = path.with_suffix(".png")
    run_cmd(["magick", "-size", f"{width}x{height}", "gradient:#1020f0-#f0b010",
             "-depth", "16", "-define", "png:bit-depth=16",
             "-define", "png:exclude-chunk=cHRM,gAMA,bKGD,sRGB,tEXt,zTXt,iTXt,date,time",
             str(png)])
    try:
        run_cmd(["cjxl", "--override_bitdepth=10", "-x", "color_space=Rec2100PQ",
                 "-d", "1", "-e", "1", str(png), str(path)])
    finally:
        png.unlink(missing_ok=True)


def make_video(path: Path, duration: float = 0.4) -> None:
    run_cmd(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"testsrc=size=64x48:rate=10:duration={duration}",
             "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
             "-shortest", "-c:v", "mpeg4", "-c:a", "aac", str(path)])
