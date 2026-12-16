"""Этап: видео → MKV/HEVC/Opus (ffmpeg / libx265 / libopus)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .. import formats, fsutil, tools
from ..models import Options, Stats
from . import runner

INPUT_EXTS = formats.MKV_INPUT_EXTS


def discover(root: Path) -> list[Path]:
    return fsutil.iter_files(root, INPUT_EXTS, skip_substrings=(".tmp_compressed",))


def required_tools(root: Path, opts: Options,
                   files: Optional[list[Path]] = None) -> set[str]:
    sources = discover(root) if files is None else files
    return {"ffmpeg", "ffprobe"} if sources else set()


def _audio_is_opus(src: Path, log) -> bool:
    res = tools.run_tool(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1", str(src)],
        log=log, timeout=120.0)
    if res.rc != 0:
        return False
    rows = [r.strip() for r in res.stdout.splitlines() if r.strip()]
    return bool(rows) and rows[0] == "opus"


def _build_cmd(src: Path, tmp: Path, opts: Options, subs_copy: bool = True) -> list:
    # -movflags относится к mp4-муксеру и для matroska не нужен;
    # незакомпилированные субтитры (например, mov_text) перекодируются в SRT.
    return [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-nostats",
        "-y", "-i", str(src),
        "-map", "0:v", "-map", "0:a?", "-map", "0:s?",
        "-map_metadata", "0", "-map_chapters", "0",
        "-c:v", "libx265", "-preset", opts.preset, "-crf", str(opts.crf),
        "-c:a", "libopus", "-b:a", opts.audio_bitrate,
        "-c:s", "copy" if subs_copy else "srt",
        str(tmp),
    ]


def _looks_like_subtitle_error(text: str) -> bool:
    low = (text or "").lower()
    return any(key in low for key in ("subtitle", "tx3g", "mov_text"))


def run(root: Path, opts: Options, log) -> Stats:
    log.stage("Этап: видео → MKV/HEVC/Opus")
    files = discover(root)
    need = required_tools(root, opts, files)
    if need:
        tools.require_tools(sorted(need))
    jobs = opts.jobs if opts.jobs > 0 else 1

    def worker(src: Path) -> runner.Outcome:
        dst = src.with_suffix(".mkv")
        if src.suffix.lower() == ".mkv" and _audio_is_opus(src, log):
            return runner.skip_outcome(src, dst, "audio-already-opus")
        out = runner.convert_one(
            src, dst, lambda tmp: _build_cmd(src, tmp, opts), log, opts,
            size_check=not opts.no_size_check, preserve_mtime=True,
            allow_inplace=True)
        if out.action == "fail" and _looks_like_subtitle_error(out.error):
            log.warn(f"Субтитры '{src}' несовместимы с copy — перекодирование в SRT")
            out = runner.convert_one(
                src, dst, lambda tmp: _build_cmd(src, tmp, opts, subs_copy=False),
                log, opts, size_check=not opts.no_size_check, preserve_mtime=True,
                allow_inplace=True)
        return out

    stats = runner.run_stage(files, worker, opts, log, jobs=jobs)
    log.stat(f"MKV ({root.name})", stats)
    return stats
