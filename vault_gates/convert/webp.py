"""Этап: изображения → WebP (cwebp, декодирование jxl/bmp через djxl/magick)."""

from __future__ import annotations

from pathlib import Path

from .. import fsutil, tools
from ..errors import ConversionError, Interrupted, ToolMissingError
from ..models import Options, Stats
from . import runner

INPUT_EXTS = {"jpg", "jpeg", "png", "bmp", "tif", "tiff", "webp", "jxl"}


def discover(root: Path) -> list[Path]:
    return fsutil.iter_files(root, INPUT_EXTS)


def _needs_tools(files: list[Path]) -> set[str]:
    need: set[str] = set()
    for src in files:
        suffix = src.suffix.lower()
        if suffix == ".webp":
            continue
        if suffix == ".png" and fsutil.is_animated_png(src):
            continue
        need.add("cwebp")
        if suffix == ".jxl":
            need.add("djxl")
        elif suffix == ".bmp":
            need.add("magick")
    return need


def required_tools(root: Path, opts: Options) -> set[str]:
    return _needs_tools(discover(root))


def _tool_error(name: str, res) -> str:
    tail = tools.tail(res.stderr) or tools.tail(res.stdout)
    msg = f"{name} завершился с кодом {res.rc}"
    if tail:
        msg += f":\n{tail}"
    return msg


def run(root: Path, opts: Options, log) -> Stats:
    log.stage("Этап: изображения → WebP")
    need = required_tools(root, opts)
    if need:
        tools.require_tools(sorted(need))
    files = discover(root)

    def worker(src: Path) -> runner.Outcome:
        suffix = src.suffix.lower()
        dst = src.with_suffix(".webp")
        if suffix == ".webp":
            return runner.skip_outcome(src, dst, "already-target")
        if suffix == ".png" and fsutil.is_animated_png(src):
            log.warn(f"APNG пропущен (анимация): '{src}'")
            return runner.skip_outcome(src, dst, "apng")

        prep_holder: list[Path] = []

        def build(tmp: Path) -> list:
            src_for_encode = src
            if suffix in (".jxl", ".bmp"):
                prep = fsutil.temp_path_for(dst.with_suffix(".png"))
                prep_holder.append(prep)
                if suffix == ".jxl":
                    res = tools.run_tool(["djxl", str(src), str(prep)], log=log)
                    if res.rc != 0 or not prep.exists() or prep.stat().st_size == 0:
                        raise ConversionError(_tool_error("djxl", res))
                else:
                    res = tools.run_tool(["magick", str(src), str(prep)], log=log)
                    if res.rc != 0 or not prep.exists() or prep.stat().st_size == 0:
                        raise ConversionError(_tool_error("magick", res))
                src_for_encode = prep
            if opts.lossy:
                return ["cwebp", "-q", str(opts.quality), "-m", str(opts.webp_method),
                        "-metadata", "all", str(src_for_encode), "-o", str(tmp)]
            return ["cwebp", "-lossless", "-z", str(opts.webp_z),
                    "-metadata", "all", str(src_for_encode), "-o", str(tmp)]

        try:
            return runner.convert_one(src, dst, build, log, opts)
        except Interrupted:
            raise
        finally:
            for prep in prep_holder:
                prep.unlink(missing_ok=True)

    stats = runner.run_stage(files, worker, opts, log)
    log.stat(f"WebP ({root.name})", stats)
    return stats
