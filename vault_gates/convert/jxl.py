"""Этап: изображения → JPEG XL (cjxl)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .. import formats, fsutil, tools
from ..models import Options, Stats
from . import runner

INPUT_EXTS = formats.JXL_INPUT_EXTS


def discover(root: Path) -> list[Path]:
    return fsutil.iter_files(root, INPUT_EXTS)


def required_tools(root: Path, opts: Options,
                   files: Optional[list[Path]] = None) -> set[str]:
    sources = discover(root) if files is None else files
    return {"cjxl"} if sources else set()


def _build_cmd(src: Path, tmp: Path, opts: Options) -> list:
    suffix = src.suffix.lower()
    is_jpeg = suffix in (".jpg", ".jpeg")
    cmd = ["cjxl"]
    if opts.lossy:
        if is_jpeg:
            cmd.append("--lossless_jpeg=0")
        if opts.distance is not None:
            cmd += ["-d", str(opts.distance)]
        else:
            cmd += ["-q", str(opts.quality)]
        cmd += ["-e", str(opts.effort), str(src), str(tmp)]
        return cmd
    if is_jpeg and not opts.no_lossless_jpeg:
        cmd += ["--lossless_jpeg=1", "-q", "100", str(src), str(tmp)]
    elif is_jpeg:
        cmd += ["--lossless_jpeg=0", "-d", "0", "-e", str(opts.effort), str(src), str(tmp)]
    else:
        cmd += ["-d", "0", "-e", str(opts.effort), str(src), str(tmp)]
    return cmd


def run(root: Path, opts: Options, log) -> Stats:
    log.stage("Этап: изображения → JPEG XL")
    files = discover(root)
    need = required_tools(root, opts, files)
    if need:
        tools.require_tools(sorted(need))

    def worker(src: Path) -> runner.Outcome:
        dst = src.with_suffix(".jxl")
        return runner.convert_one(src, dst, lambda tmp: _build_cmd(src, tmp, opts),
                                  log, opts,
                                  size_check=opts.lossy and not opts.no_size_check)

    stats = runner.run_stage(files, worker, opts, log)
    log.stat(f"JPEG XL ({root.name})", stats)
    return stats
