"""Этап: видео → MKV/HEVC/Opus (ffmpeg / libx265 / libopus)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from .. import formats, fsutil, tools
from ..models import Options, Stats
from ..runlog import LogSink
from . import runner

INPUT_EXTS = formats.MKV_INPUT_EXTS

# Кодеки субтитров, которые matroska принимает «как есть» (-c:s copy)
SUB_COPY_OK = {
    "subrip", "srt", "ass", "ssa", "webvtt",
    "hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle",
}


def discover(root: Path) -> list[Path]:
    return fsutil.iter_files(root, INPUT_EXTS, skip_substrings=(".tmp_compressed",))


def required_tools(root: Path, opts: Options,
                   files: Optional[list[Path]] = None) -> set[str]:
    sources = discover(root) if files is None else files
    return {"ffmpeg", "ffprobe"} if sources else set()


def _probe_streams(src: Path, log: LogSink) -> dict[str, list[str]]:
    """Кодеки потоков файла одним вызовом ffprobe; пустой словарь при сбое."""
    res = tools.run_tool(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name",
         "-of", "json", str(src)],
        log=log, timeout=120.0)
    if res.rc != 0:
        return {}
    try:
        payload = json.loads(res.stdout or "")
    except ValueError:
        return {}
    streams = payload.get("streams") if isinstance(payload, dict) else None
    codecs: dict[str, list[str]] = {"video": [], "audio": [], "subtitle": []}
    for item in streams if isinstance(streams, list) else []:
        if not isinstance(item, dict):
            continue
        ctype = item.get("codec_type")
        cname = item.get("codec_name")
        if ctype in codecs and isinstance(cname, str):
            codecs[ctype].append(cname)
    return codecs


def _already_target(probe: dict[str, list[str]]) -> bool:
    """Видео уже HEVC и первая аудиодорожка уже Opus — перекодировать нечего."""
    videos = probe.get("video") or []
    audios = probe.get("audio") or []
    return videos[:1] == ["hevc"] and audios[:1] == ["opus"]


def _subs_copy_ok(probe: dict[str, list[str]]) -> bool:
    """Все дорожки субтитров совместимы с `-c:s copy` в matroska."""
    return all(codec in SUB_COPY_OK for codec in (probe.get("subtitle") or []))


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


def run(root: Path, opts: Options, log: LogSink) -> Stats:
    log.stage("Этап: видео → MKV/HEVC/Opus")
    files = discover(root)
    need = required_tools(root, opts, files)
    if need:
        tools.require_tools(sorted(need))
    jobs = opts.jobs if opts.jobs > 0 else 1

    def worker(src: Path) -> runner.Outcome:
        dst = src.with_suffix(".mkv")
        probe = _probe_streams(src, log)
        if src.suffix.lower() == ".mkv" and _already_target(probe):
            return runner.skip_outcome(src, dst, "audio-already-opus")
        subs_copy = _subs_copy_ok(probe)
        if not subs_copy:
            log.warn(f"Субтитры '{src}' несовместимы с copy — перекодирование в SRT")
        out = runner.convert_one(
            src, dst, lambda tmp: _build_cmd(src, tmp, opts, subs_copy=subs_copy),
            log, opts, size_check=not opts.no_size_check, preserve_mtime=True,
            allow_inplace=True)
        if out.action == "fail" and subs_copy and _looks_like_subtitle_error(out.error):
            log.warn(f"Субтитры '{src}' несовместимы с copy — перекодирование в SRT")
            out = runner.convert_one(
                src, dst, lambda tmp: _build_cmd(src, tmp, opts, subs_copy=False),
                log, opts, size_check=not opts.no_size_check, preserve_mtime=True,
                allow_inplace=True)
        return out

    stats = runner.run_stage(files, worker, opts, log, jobs=jobs)
    log.stat(f"MKV ({root.name})", stats)
    return stats
