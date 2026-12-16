"""Общие помощники тестов."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from vault_gates.logging_setup import Console, RunLog


def make_log(tmp: Path, name: str = "test", manifest: bool = True) -> RunLog:
    log_dir = tmp / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = log_dir / f"{name}.jsonl" if manifest else None
    return RunLog(log_dir / f"{name}.log", Console(no_color=True, table_style="plain"),
                  manifest_path=manifest_path)


def which(name: str) -> bool:
    return shutil.which(name) is not None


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


def make_video(path: Path, duration: float = 0.4) -> None:
    run_cmd(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"testsrc=size=64x48:rate=10:duration={duration}",
             "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
             "-shortest", "-c:v", "mpeg4", "-c:a", "aac", str(path)])
