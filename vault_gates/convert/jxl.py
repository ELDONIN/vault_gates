"""Этап: изображения → JPEG XL (cjxl).

Ultra HDR JPEG (карта усиления) декодируется в HDR-пиксели (Rec.2100 PQ,
16-бит PNG через ImageMagick) и кодируется настоящим HDR-JXL; в lossless-режиме
(`--lossless`, без `--no-lossless-jpeg`) сохраняется lossless JPEG-транскод —
файл восстанавливается байт-в-байт вместе с картой усиления.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .. import formats, fsutil, hdr
from ..models import DEFAULT_JXL_DISTANCE, Options, Stats
from ..runlog import LogSink
from . import runner

INPUT_EXTS = formats.JXL_INPUT_EXTS


def discover(root: Path) -> list[Path]:
    return fsutil.iter_files(root, INPUT_EXTS)


def _needed_tools(files: list[Path], infos: dict[str, hdr.HdrInfo]) -> set[str]:
    """Утилиты этапа по файлам: cjxl для входов, magick + Ultra HDR для Ultra HDR."""
    need: set[str] = {"cjxl"} if files else set()
    if any(info.kind == hdr.KIND_ULTRA_HDR for info in infos.values()):
        need |= {"magick", hdr.UHDR_CAPABILITY}
    return need


def required_tools(root: Path, opts: Options,
                   files: Optional[list[Path]] = None) -> set[str]:
    sources = discover(root) if files is None else files
    if not sources:
        return set()
    return _needed_tools(sources, hdr.classify_batch(sources))


def _build_cmd(src: Path, tmp: Path, opts: Options, color_space: str = "") -> list:
    suffix = src.suffix.lower()
    is_jpeg = suffix in (".jpg", ".jpeg")
    cmd = ["cjxl"]
    if opts.jxl_lossy:
        if is_jpeg:
            cmd.append("--lossless_jpeg=0")
        if opts.distance is not None:
            cmd += ["-d", f"{opts.distance:g}"]
        elif opts.quality is not None:
            cmd += ["-q", str(opts.quality)]
        else:
            cmd += ["-d", f"{DEFAULT_JXL_DISTANCE:g}"]
        tail = ["-e", str(opts.effort)]
    elif is_jpeg and not opts.no_lossless_jpeg:
        cmd += ["--lossless_jpeg=1"]
        tail = ["-q", "100"]
    elif is_jpeg:
        cmd += ["--lossless_jpeg=0", "-d", "0"]
        tail = ["-e", str(opts.effort)]
    else:
        cmd += ["-d", "0"]
        tail = ["-e", str(opts.effort)]
    if color_space:
        tail += ["-x", f"color_space={color_space}"]
    return cmd + tail + [str(src), str(tmp)]


def _build_hdr_cmd(png: Path, tmp: Path, opts: Options) -> list:
    """Команда для HDR-пикселей: 10 бит, Rec.2100 PQ (после Ultra HDR/magick)."""
    if opts.jxl_lossy:
        if opts.distance is not None:
            setting = ["-d", f"{opts.distance:g}"]
        elif opts.quality is not None:
            setting = ["-q", str(opts.quality)]
        else:
            setting = ["-d", f"{DEFAULT_JXL_DISTANCE:g}"]
    else:
        setting = ["-d", "0"]
    return ["cjxl", "--override_bitdepth=10", *setting, "-e", str(opts.effort),
            "-x", "color_space=Rec2100PQ", str(png), str(tmp)]


def _convert_ultra_hdr(src: Path, dst: Path, opts: Options, log: LogSink) -> runner.Outcome:
    """Ultra HDR JPEG → HDR-JXL (Rec.2100 PQ, 10 бит)."""
    prep: list[Path] = []

    def build(tmp: Path) -> list:
        png = fsutil.temp_path_for(dst.with_suffix(".png"))
        prep.append(png)
        hdr.uhdr_to_pq_png(src, png, log)
        return _build_hdr_cmd(png, tmp, opts)

    try:
        return runner.convert_one(src, dst, build, log, opts,
                                  size_check=opts.jxl_lossy and not opts.no_size_check)
    finally:
        for path in prep:
            path.unlink(missing_ok=True)


def run(root: Path, opts: Options, log: LogSink) -> Stats:
    log.stage("Этап: изображения → JPEG XL")
    files = discover(root)
    hdr.require_capabilities({"cjxl"} if files else set())
    infos = hdr.classify_batch(files, log)
    hdr.require_capabilities(_needed_tools(files, infos))

    def worker(src: Path) -> runner.Outcome:
        dst = src.with_suffix(".jxl")
        info = infos.get(str(src), hdr.HdrInfo())
        if info.kind == hdr.KIND_ULTRA_HDR:
            if not opts.jxl_lossy and not opts.no_lossless_jpeg:
                # lossless JPEG-транскод сохраняет файл целиком (включая карту усиления)
                log.info(f"HDR: '{src.name}' — Ultra HDR сохраняется lossless "
                         "JPEG-транскодом (битстрим + карта усиления)")
                return runner.convert_one(src, dst,
                                          lambda tmp: _build_cmd(src, tmp, opts),
                                          log, opts, size_check=False)
            return _convert_ultra_hdr(src, dst, opts, log)
        color_space = info.cjxl_color_space() if info.kind == hdr.KIND_HDR else ""
        return runner.convert_one(src, dst,
                                  lambda tmp: _build_cmd(src, tmp, opts, color_space),
                                  log, opts,
                                  size_check=opts.jxl_lossy and not opts.no_size_check)

    stats = runner.run_stage(files, worker, opts, log)
    log.stat(f"JPEG XL ({root.name})", stats)
    return stats
