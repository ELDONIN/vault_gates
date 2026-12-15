"""Этап: аудио → Opus (ffmpeg / libopus)."""

from __future__ import annotations

from pathlib import Path

from .. import fsutil, tools
from ..models import Options, Stats
from . import runner

INPUT_EXTS = {"mp3", "flac", "wav", "m4a", "aac", "ogg", "wma", "aiff", "alac"}


def discover(root: Path) -> list[Path]:
    return fsutil.iter_files(root, INPUT_EXTS)


def required_tools(root: Path, opts: Options) -> set[str]:
    return {"ffmpeg"} if discover(root) else set()


def run(root: Path, opts: Options, log) -> Stats:
    log.stage("Этап: аудио → Opus")
    need = required_tools(root, opts)
    if need:
        tools.require_tools(sorted(need))
    files = discover(root)

    def worker(src: Path) -> runner.Outcome:
        dst = src.with_suffix(".opus")

        def build(tmp: Path) -> list:
            return ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(src),
                    "-c:a", "libopus", "-b:a", opts.audio_bitrate,
                    "-vbr", opts.vbr, str(tmp)]

        return runner.convert_one(src, dst, build, log, opts)

    stats = runner.run_stage(files, worker, opts, log)
    log.stat(f"Opus ({root.name})", stats)
    return stats
