"""Этап: изображения → WebP (cwebp, декодирование jxl/bmp через djxl/magick).

WebP хранит только 8 бит/канал в SDR, поэтому HDR-источники (Ultra HDR JPEG,
HDR-JXL и т.п.) тонмапятся в SDR и в лог пишется предупреждение: HDR в WebP
не сохраняется.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .. import formats, fsutil, hdr, tools
from ..errors import ConversionError, Interrupted
from ..models import DEFAULT_WEBP_LOSSY_QUALITY, Options, Stats
from ..runlog import LogSink
from . import runner

INPUT_EXTS = formats.WEBP_INPUT_EXTS


def discover(root: Path) -> list[Path]:
    return fsutil.iter_files(root, INPUT_EXTS)


def _build_cmd(src: Path, tmp: Path, opts: Options, metadata: str = "all") -> list:
    if opts.webp_lossy:
        quality = (opts.quality if opts.quality is not None
                   else DEFAULT_WEBP_LOSSY_QUALITY)
        return ["cwebp", "-q", str(quality), "-m", str(opts.webp_method),
                "-metadata", metadata, str(src), "-o", str(tmp)]
    return ["cwebp", "-lossless", "-z", str(opts.webp_z),
            "-metadata", metadata, str(src), "-o", str(tmp)]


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
            need.add("jxlinfo")
        elif suffix == ".bmp":
            need.add("magick")
    return need


def required_tools(root: Path, opts: Options,
                   files: Optional[list[Path]] = None) -> set[str]:
    """Утилиты этапа, включая HDR-ветки (тонмаппинг, Ultra HDR)."""
    sources = discover(root) if files is None else files
    need = _needs_tools(sources)
    if not sources:
        return need
    infos = hdr.classify_batch(sources)
    need |= _hdr_tools(sources, infos)
    if any(info.kind == hdr.KIND_ULTRA_HDR for info in infos.values()):
        need.add(hdr.UHDR_CAPABILITY)
    return need


def _hdr_tools(files: list[Path], infos: dict[str, hdr.HdrInfo]) -> set[str]:
    """Утилиты, нужные для HDR-файлов этапа (тонмаппинг HDR → SDR)."""
    need: set[str] = set()
    for src in files:
        info = infos.get(str(src), hdr.HdrInfo())
        if info.kind == hdr.KIND_ULTRA_HDR:
            need.add("magick")
        elif info.kind == hdr.KIND_HDR and src.suffix.lower() != ".jxl":
            need.update({"magick", "ffmpeg"})
    return need


def run(root: Path, opts: Options, log: LogSink) -> Stats:
    log.stage("Этап: изображения → WebP")
    files = discover(root)
    need = _needs_tools(files)
    if need:
        tools.require_tools(sorted(need))
    infos = hdr.classify_batch(files, log)
    hdr_need = _hdr_tools(files, infos)
    if any(info.kind == hdr.KIND_ULTRA_HDR for info in infos.values()):
        hdr_need.add(hdr.UHDR_CAPABILITY)
    hdr.require_capabilities(hdr_need)

    def worker(src: Path) -> runner.Outcome:
        suffix = src.suffix.lower()
        dst = src.with_suffix(".webp")
        if suffix == ".webp":
            return runner.skip_outcome(src, dst, "already-target")
        if suffix == ".png" and fsutil.is_animated_png(src):
            log.warn(f"APNG пропущен (анимация): '{src}'")
            return runner.skip_outcome(src, dst, "apng")
        info = infos.get(str(src), hdr.HdrInfo())
        metadata = "icc,exif" if info.xmp_hdrgm else "all"

        prep_holder: list[Path] = []

        def build(tmp: Path) -> list:
            if info.is_hdr:
                prep = fsutil.temp_path_for(dst.with_suffix(".png"))
                prep_holder.append(prep)
                hdr.tonemap_to_srgb_png(src, info, prep, log)
                log.warn(f"HDR → SDR (тонмаппинг): '{src}' — {info.detail}; "
                         "в WebP HDR не сохраняется")
                return _build_cmd(prep, tmp, opts, metadata="icc,exif")
            if info.kind == hdr.KIND_HIGH_DEPTH:
                log.warn(f"WebP — только 8 бит/канал: '{src}' — {info.detail}; "
                         "разрядность будет уменьшена")
            src_for_encode = src
            if suffix in (".jxl", ".bmp"):
                prep = fsutil.temp_path_for(dst.with_suffix(".png"))
                prep_holder.append(prep)
                if suffix == ".jxl":
                    res = tools.run_tool(["djxl", str(src), str(prep)], log=log)
                    if res.rc != 0 or not prep.exists() or prep.stat().st_size == 0:
                        raise ConversionError(tools.tool_error("djxl", res))
                else:
                    res = tools.run_tool(["magick", str(src), str(prep)], log=log)
                    if res.rc != 0 or not prep.exists() or prep.stat().st_size == 0:
                        raise ConversionError(tools.tool_error("magick", res))
                src_for_encode = prep
            return _build_cmd(src_for_encode, tmp, opts, metadata=metadata)

        try:
            return runner.convert_one(src, dst, build, log, opts,
                                      size_check=opts.webp_lossy and not opts.no_size_check)
        except Interrupted:
            raise
        finally:
            for prep in prep_holder:
                prep.unlink(missing_ok=True)

    stats = runner.run_stage(files, worker, opts, log)
    log.stat(f"WebP ({root.name})", stats)
    return stats
