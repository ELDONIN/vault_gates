"""Этап: аудио → Opus (ffmpeg / libopus)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .. import formats, fsutil, tools
from ..models import Options, Stats
from ..runlog import LogSink
from . import runner

INPUT_EXTS = formats.OPUS_INPUT_EXTS


def discover(root: Path) -> list[Path]:
    return fsutil.iter_files(root, INPUT_EXTS)


def required_tools(root: Path, opts: Options,
                   files: Optional[list[Path]] = None) -> set[str]:
    sources = discover(root) if files is None else files
    return {"ffmpeg"} if sources else set()


def run(root: Path, opts: Options, log: LogSink) -> Stats:
    log.stage("Этап: аудио → Opus")
    files = discover(root)
    need = required_tools(root, opts, files)
    if need:
        tools.require_tools(sorted(need))

    def worker(src: Path) -> runner.Outcome:
        dst = src.with_suffix(".opus")

        def build(tmp: Path) -> list:
            return ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(src),
                    "-c:a", "libopus", "-b:a", opts.audio_bitrate,
                    "-vbr", opts.vbr, str(tmp)]

        return runner.convert_one(src, dst, build, log, opts,
                                  size_check=not opts.no_size_check)

    stats = runner.run_stage(files, worker, opts, log)
    log.stat(f"Opus ({root.name})", stats)
    return stats
