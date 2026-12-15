"""Этап: видео → MKV/HEVC/Opus (ffmpeg / libx265 / libopus)."""

from __future__ import annotations

import os
from pathlib import Path

from .. import fsutil, tools
from ..errors import ConversionError, Interrupted
from ..models import Options, Stats
from . import runner

INPUT_EXTS = {"mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v",
              "mpg", "mpeg", "ts", "m2ts"}


def discover(root: Path) -> list[Path]:
    return fsutil.iter_files(root, INPUT_EXTS, skip_substrings=(".tmp_compressed",))


def required_tools(root: Path, opts: Options) -> set[str]:
    return {"ffmpeg", "ffprobe"} if discover(root) else set()


def _audio_is_opus(src: Path, log) -> bool:
    res = tools.run_tool(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1", str(src)],
        log=log)
    if res.rc != 0:
        return False
    rows = [r.strip() for r in res.stdout.splitlines() if r.strip()]
    return bool(rows) and rows[0] == "opus"


def run(root: Path, opts: Options, log) -> Stats:
    log.stage("Этап: видео → MKV/HEVC/Opus")
    need = required_tools(root, opts)
    if need:
        tools.require_tools(sorted(need))
    files = discover(root)
    jobs = opts.jobs if opts.jobs > 0 else 1

    def worker(src: Path) -> runner.Outcome:
        dst = src.with_suffix(".mkv")
        suffix = src.suffix.lower()
        if suffix == ".mkv":
            if _audio_is_opus(src, log):
                return runner.skip_outcome(src, dst, "audio-already-opus")
        elif dst.exists() and not opts.overwrite:
            return runner.skip_outcome(src, dst, "exists")
        if opts.dry_run:
            log.info(f"[dry-run] '{src.name}' -> '{dst.name}'")
            return runner.Outcome(src, dst, "ok", "dry-run", runner.size_of(src), 0)

        src_size = runner.size_of(src)
        tmp = src.parent / f"{src.stem}.tmp_compressed.mkv"
        try:
            cmd = [
                "ffmpeg", "-y", "-i", str(src),
                "-map", "0:v", "-map", "0:a?", "-map", "0:s?",
                "-map_metadata", "0", "-map_chapters", "0",
                "-c:v", "libx265", "-preset", opts.preset, "-crf", str(opts.crf),
                "-c:a", "libopus", "-b:a", opts.audio_bitrate,
                "-c:s", "copy", "-movflags", "use_metadata_tags",
                str(tmp),
            ]
            res = tools.run_tool(cmd, log=log)
            ok = res.rc == 0 and tmp.exists() and tmp.stat().st_size > 0
            if not ok:
                tail = tools.tail(res.stderr) or tools.tail(res.stdout)
                msg = f"ffmpeg завершился с кодом {res.rc}"
                if tail:
                    msg += f":\n{tail}"
                raise ConversionError(msg)
            new_size = tmp.stat().st_size
            if not opts.no_size_check and new_size >= src_size:
                tmp.unlink(missing_ok=True)
                return runner.Outcome(src, dst, "skip", "not-smaller", src_size, new_size)
            st = src.stat()
            os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.replace(tmp, dst)
            if dst != src and not opts.keep_source:
                try:
                    src.unlink()
                except OSError as exc:
                    log.warn(f"Не удалось удалить исходник '{src}': {exc}")
            return runner.Outcome(src, dst, "ok", "", src_size, new_size)
        except Interrupted:
            tmp.unlink(missing_ok=True)
            raise
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            return runner.Outcome(src, dst, "fail", str(exc), src_size, 0)

    stats = runner.run_stage(files, worker, opts, log, jobs=jobs)
    log.stat(f"MKV ({root.name})", stats)
    return stats
