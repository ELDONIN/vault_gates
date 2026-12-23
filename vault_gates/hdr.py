"""HDR и расширенный цветовой охват: детект, подготовка HDR и тонмаппинг.

Фото с телефонов часто сохраняются как Ultra HDR JPEG: обычный 8-битный
SDR-кадр + карта усиления (второе изображение в MPF; параметры — в XMP hdrgm
или в бинарном блоке ISO/IEC 21496-1). `cjxl`/`cwebp` видят только основной
кадр, поэтому HDR потерялся бы молча. Здесь собраны:

- `classify_batch` — тип файла: обычный SDR, Ultra HDR JPEG, HDR-пиксели
  (PQ/HLG) или просто повышенная разрядность (`high-depth`);
- `uhdr_to_pq_png` — Ultra HDR JPEG → 16-бит PNG в Rec.2100 PQ (через
  ImageMagick с кодером UHDR, пакет libultrahdr); для файлов с бинарным
  блоком ISO/IEC 21496-1, который libultrahdr не читает, метка APP2
  маскируется в копии файла, чтобы параметры взялись из XMP hdrgm;
- `tonemap_to_srgb_png` — HDR → SDR-тонмаппинг (для этапов, которые HDR не
  умеют: WebP и PDF): HDR-JXL — `djxl --display_nits`, остальное — ffmpeg
  (zimg: zscale + tonemap) после `uhdr_to_pq_png`.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Sequence

from . import context, fsutil, tools
from .errors import ConversionError, Interrupted, ToolMissingError
from .runlog import LogSink

DEFAULT_TONEMAP_NITS = 203  # пиковая яркость типичного SDR-экрана, нит
PROBE_TIMEOUT = 120.0
DECODE_TIMEOUT = 300.0
STAT_BATCH_SIZE = 200

KIND_SDR = "sdr"
KIND_ULTRA_HDR = "ultra-hdr"    # JPEG с картой усиления (MPF + hdrgm/ISO 21496-1)
KIND_HDR = "hdr-pixels"         # пиксели HDR: PQ/HLG (JXL, PNG/TIFF)
KIND_HIGH_DEPTH = "high-depth"  # >8 бит/канал без HDR-переноса

# Пространство имён блока ISO/IEC 21496-1 (метаданные карты усиления) в APP2.
_ISO_GAINMAP_NS = b"urn:iso:std:iso:ts:21496:-1"

_TRANSFER_ZSCALE = {"pq": "smpte2084", "hlg": "arib-std-b67"}
_TRANSFER_CJXL = {"pq": "Rec2100PQ", "hlg": "Rec2100HLG"}

_EXIFTOOL_TAGS = [
    "-MPF:NumberOfImages", "-XMP-hdrgm:Version",
    "-BitsPerSample", "-BitDepth", "-ICC_Profile:ProfileDescription",
    "-TransferCharacteristics", "-ColorPrimaries",
]

_JXL_BITS_RE = re.compile(r",\s*(\d+)-bit\b")
_PQ_RE = re.compile(r"\bpq\b")

# Псевдо-имя в наборах required_tools: это не отдельная утилита, а проверка
# поддержки Ultra HDR в ImageMagick (кодер UHDR из пакета libultrahdr).
UHDR_CAPABILITY = "uhdr-support"


@dataclass(frozen=True)
class HdrInfo:
    """Тип файла по цветовому диапазону."""

    kind: str = KIND_SDR
    detail: str = ""         # человекочитаемое пояснение для лога
    transfer: str = ""       # "pq" | "hlg" | "" ("ultra-hdr" — карта усиления)
    xmp_hdrgm: bool = False  # в XMP есть hdrgm (при переносе в WebP — лишнее)

    @property
    def is_hdr(self) -> bool:
        return self.kind in (KIND_ULTRA_HDR, KIND_HDR)

    def cjxl_color_space(self) -> str:
        """Значение для `cjxl -x color_space=…` по переносу HDR-пикселей."""
        return _TRANSFER_CJXL.get(self.transfer, "")


def _as_int(value) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    if not text:
        return 0
    try:
        return int(float(text))
    except ValueError:
        return 0


def _transfer_of(icc: str, tag: str) -> str:
    low = icc.lower()
    if "smpte2084" in low or "hdr10" in low or "dolby" in low or _PQ_RE.search(low):
        return "pq"
    if "arib-std-b67" in low or "hlg" in low or "hybrid log" in low:
        return "hlg"
    code = _as_int(tag)
    if code == 16:  # EXIF TransferCharacteristics: 16 — PQ
        return "pq"
    if code == 18:  # 18 — HLG
        return "hlg"
    return ""


def _classify_exiftool(item: dict, suffix: str) -> HdrInfo:
    if suffix in ("jpg", "jpeg"):
        mpf = _as_int(item.get("NumberOfImages"))
        hdrgm = item.get("Version") is not None
        if mpf >= 2 or hdrgm:
            return HdrInfo(KIND_ULTRA_HDR, "Ultra HDR JPEG (карта усиления)",
                           transfer="gainmap", xmp_hdrgm=hdrgm)
        return HdrInfo()
    bits = _as_int(item.get("BitDepth")) or _as_int(item.get("BitsPerSample"))
    transfer = _transfer_of(str(item.get("ProfileDescription") or ""),
                            str(item.get("TransferCharacteristics") or ""))
    if transfer:
        return HdrInfo(KIND_HDR, f"HDR ({transfer.upper()}, {bits or '?'} бит)",
                       transfer=transfer)
    if bits > 8:
        return HdrInfo(KIND_HIGH_DEPTH, f"{bits} бит/канал")
    return HdrInfo()


def _parse_payload(res, chunk: Sequence[Path]) -> dict[str, dict]:
    """Разобрать JSON-ответ exiftool в словарь {str(путь): теги}."""
    if res is None or not (res.stdout or "").strip():
        return {}
    try:
        payload = json.loads(res.stdout)
    except ValueError:
        return {}
    if not isinstance(payload, list):
        return {}
    by_key = {str(p): str(p) for p in chunk}
    by_abspath = {os.path.abspath(str(p)): str(p) for p in chunk}
    result: dict[str, dict] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        source = item.get("SourceFile")
        if not isinstance(source, str):
            continue
        key = by_key.get(source) or by_abspath.get(os.path.abspath(source))
        if key is not None:
            result[key] = item
    return result


def _jxl_xmp_has_hdrgm(path: Path) -> bool:
    """Есть ли в XMP `.jxl` разметка hdrgm (карта усиления исходного JPEG)."""
    if tools.which("djxl") is None:
        return False
    tmp = fsutil.temp_path_for(path.with_suffix(".xmp"))
    try:
        res = tools.run_tool(
            ["djxl", str(path), str(tmp), "--output_format", "xmp"],
            timeout=PROBE_TIMEOUT)
        if res.rc != 0 or not tmp.exists():
            return False
        return b"hdrgm" in tmp.read_bytes()
    except Interrupted:
        raise
    except Exception:
        return False
    finally:
        tmp.unlink(missing_ok=True)


def classify_jxl(path: Path, log: Optional[LogSink] = None) -> HdrInfo:
    """Классифицировать `.jxl` по выводу `jxlinfo` (перенос, битность, XMP)."""
    if tools.which("jxlinfo") is None:
        return HdrInfo()
    try:
        res = tools.run_tool(["jxlinfo", str(path)], log=log, timeout=PROBE_TIMEOUT)
    except Interrupted:
        raise
    except Exception:
        return HdrInfo()
    text = res.stdout or ""
    if res.rc != 0 or not text:
        return HdrInfo()
    transfer = ""
    if "Transfer function: PQ" in text:
        transfer = "pq"
    elif "Transfer function: HLG" in text:
        transfer = "hlg"
    match = _JXL_BITS_RE.search(text)
    bits = int(match.group(1)) if match else 0
    if transfer:
        return HdrInfo(KIND_HDR, f"HDR-JXL ({transfer.upper()}, {bits or '?'} бит)",
                       transfer=transfer)
    if bits > 8:
        return HdrInfo(KIND_HIGH_DEPTH, f"{bits} бит/канал")
    xmp_hdrgm = _jxl_xmp_has_hdrgm(path) if "xml metadata" in text else False
    return HdrInfo(xmp_hdrgm=xmp_hdrgm)


def _classify_cache_key(path: Path) -> Optional[tuple[str, int, int]]:
    """Ключ кэша классификации: путь + размер + mtime (файл мог измениться)."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (str(path), st.st_size, st.st_mtime_ns)


def _classify_memo() -> dict:
    """Кэш HdrInfo в контексте запуска: pre-flight и этап не проверяют дважды."""
    cache = context.current().cache
    memo = cache.get("hdr_classify")
    if not isinstance(memo, dict):
        memo = {}
        cache["hdr_classify"] = memo
    return memo


def classify_batch(paths: Sequence[Path], log: Optional[LogSink] = None
                   ) -> dict[str, HdrInfo]:
    """Классифицировать файлы: {str(путь): HdrInfo} (батч exiftool + jxlinfo).

    Результаты кэшируются в контексте запуска по (путь, размер, mtime_ns),
    поэтому pre-flight (`required_tools`) и сам этап не запускают exiftool /
    jxlinfo / djxl для одного и того же файла повторно. Новый запуск
    (новый `RunContext`) классифицирует файлы заново.
    """
    memo = _classify_memo()
    result: dict[str, HdrInfo] = {}
    pending: list[Path] = []
    for path in paths:
        key = _classify_cache_key(path)
        cached = memo.get(key) if key is not None else None
        if isinstance(cached, HdrInfo):
            result[str(path)] = cached
        else:
            pending.append(path)
    if not pending:
        return result
    fresh = _classify_uncached(pending, log)
    result.update(fresh)
    for path in pending:
        key = _classify_cache_key(path)
        info = fresh.get(str(path))
        if key is not None and info is not None:
            memo[key] = info
    return result


def _classify_uncached(paths: Sequence[Path], log: Optional[LogSink] = None
                       ) -> dict[str, HdrInfo]:
    """Классификация без кэша: батч exiftool для jpg/jpeg/png/tif + jxlinfo для jxl."""
    result: dict[str, HdrInfo] = {}
    exif_paths: list[Path] = []
    for path in paths:
        suffix = path.suffix.lower().lstrip(".")
        if suffix == "jxl":
            result[str(path)] = classify_jxl(path, log)
        elif suffix in ("jpg", "jpeg", "png", "tif", "tiff"):
            exif_paths.append(path)
        else:
            result[str(path)] = HdrInfo()
    if not exif_paths:
        return result
    if tools.which("exiftool") is None:
        if log is not None:
            log.warn("HDR-детект недоступен (нет exiftool): "
                     "HDR-фото будут обработаны как обычные файлы")
        for path in exif_paths:
            result[str(path)] = HdrInfo()
        return result
    for start in range(0, len(exif_paths), STAT_BATCH_SIZE):
        if context.current().cancelled:
            raise Interrupted()
        chunk = exif_paths[start:start + STAT_BATCH_SIZE]
        cmd = ["exiftool", "-j", "-n", "-q", "-q", *_EXIFTOOL_TAGS, "--",
               *[str(p) for p in chunk]]
        try:
            res = tools.run_tool(cmd, log=log, timeout=PROBE_TIMEOUT)
        except Interrupted:
            raise
        except Exception:
            res = None
        payload = _parse_payload(res, chunk)
        for path in chunk:
            suffix = path.suffix.lower().lstrip(".")
            result[str(path)] = _classify_exiftool(payload.get(str(path), {}), suffix)
    return result


# ---------------------------------------------------------------------------
# Проверка поддержки Ultra HDR в ImageMagick (нужен libultrahdr)
# ---------------------------------------------------------------------------

def _probe_uhdr_support() -> bool:
    """Фактическая проверка поддержки Ultra HDR в ImageMagick (без кэша)."""
    if tools.which("magick") is None:
        return False
    try:
        res = tools.run_tool(["magick", "-list", "format"], timeout=PROBE_TIMEOUT)
    except Interrupted:
        raise
    except Exception:
        return False
    if res.rc != 0:
        return False
    return any(" UHDR" in line and "rw" in line for line in res.stdout.splitlines())


def uhdr_supported() -> bool:
    """Умеет ли ImageMagick читать Ultra HDR (кодер UHDR из пакета libultrahdr).

    Результат кэшируется в контексте запуска (`context.RunContext.cache`):
    новый запуск (новый контекст) проверяет поддержку заново.
    """
    cache = context.current().cache
    if "uhdr_supported" not in cache:
        cache["uhdr_supported"] = _probe_uhdr_support()
    return bool(cache["uhdr_supported"])


def require_uhdr_support() -> None:
    """Ошибка до начала обработки, если ImageMagick без поддержки Ultra HDR."""
    if not uhdr_supported():
        raise ToolMissingError(
            "Не найдена поддержка Ultra HDR в ImageMagick (пакет libultrahdr, "
            "нужен для HDR-фото): pacman -S libultrahdr")


def split_capabilities(need: Iterable[str]) -> tuple[list[str], bool]:
    """Разделить набор required_tools на имена утилит и флаг поддержки Ultra HDR."""
    names = sorted(n for n in need if n != UHDR_CAPABILITY)
    return names, UHDR_CAPABILITY in set(need)


def require_capabilities(need: Iterable[str]) -> None:
    """Проверить утилиты стадии и (при необходимости) поддержку Ultra HDR."""
    names, needs_uhdr = split_capabilities(need)
    if names:
        tools.require_tools(names)
    if needs_uhdr:
        require_uhdr_support()


# ---------------------------------------------------------------------------
# Ultra HDR JPEG → HDR (Rec.2100 PQ, 16-бит PNG)
# ---------------------------------------------------------------------------

def mask_iso_gainmap(src: Path, dst: Path) -> int:
    """Скопировать JPEG, замаскировав APP2-блоки ISO/IEC 21496-1.

    libultrahdr не читает блоки ISO/IEC 21496-1 с версией больше 0 (их пишут
    некоторые телефоны) и падает вместо разбора XMP hdrgm. Метка APP2
    (FF E2) заменяется на APP15 (FF EF): содержимое и размер файла не
    меняются, смещения MPF остаются верными, а libultrahdr берёт параметры
    из XMP. Возвращает число замаскированных сегментов.
    """
    data = bytearray(src.read_bytes())
    patched = 0
    index = 0
    while True:
        found = data.find(_ISO_GAINMAP_NS, index)
        if found < 0:
            break
        if found >= 4 and data[found - 4] == 0xFF and data[found - 3] == 0xE2:
            data[found - 3] = 0xEF
            patched += 1
        index = found + 1
    if patched:
        dst.write_bytes(bytes(data))
    return patched


def _uhdr_pq_cmd(src: Path, dst_png: Path) -> list:
    """Команда ImageMagick: Ultra HDR → 16-бит PNG в Rec.2100 PQ.

    Профили ICC/XMP и hdrgm не переносятся (иначе PNG «врёт» о цветовом
    пространстве и тянет мегабайты карты усиления); EXIF сохраняется.
    Цветовые чанки PNG отключены, чтобы `cjxl -x color_space=Rec2100PQ`
    не был перекрыт унаследованным sRGB/P3.
    """
    return [
        "magick",
        "-define", "uhdr:output-color-transfer=pq",
        "-define", "profile:skip=HDRGM,ICC",
        f"UHDR:{src}",
        "-depth", "16",
        "-define", "png:bit-depth=16",
        "-define", "png:exclude-chunk=cHRM,gAMA,bKGD,sRGB,tEXt,zTXt,iTXt,date,time",
        str(dst_png),
    ]


def _ok(res, path: Path) -> bool:
    return (res is not None and res.rc == 0 and path.exists()
            and path.stat().st_size > 0)


def uhdr_to_pq_png(src: Path, dst_png: Path, log: Optional[LogSink] = None) -> None:
    """Ultra HDR JPEG → 16-бит PNG в Rec.2100 PQ (10-битные значения)."""
    res = tools.run_tool(_uhdr_pq_cmd(src, dst_png), log=log, timeout=DECODE_TIMEOUT)
    if _ok(res, dst_png):
        return
    masked = fsutil.temp_path_for(src)
    try:
        if mask_iso_gainmap(src, masked) > 0:
            res = tools.run_tool(_uhdr_pq_cmd(masked, dst_png), log=log,
                                 timeout=DECODE_TIMEOUT)
            if _ok(res, dst_png):
                return
    finally:
        masked.unlink(missing_ok=True)
    dst_png.unlink(missing_ok=True)
    raise ConversionError(tools.tool_error("magick", res))


# ---------------------------------------------------------------------------
# HDR → SDR (тонмаппинг)
# ---------------------------------------------------------------------------

def _tonemap_filter(transfer: str) -> str:
    """Фильтр ffmpeg: PQ/HLG (Rec.2020) → линейный свет → тоне мап → sRGB."""
    tin = _TRANSFER_ZSCALE.get(transfer, "smpte2084")
    return (f"format=gbrp16le,"
            f"zscale=tin={tin}:rin=full:t=linear:npl={DEFAULT_TONEMAP_NITS},"
            f"format=gbrpf32le,tonemap=hable:desat=0,"
            f"zscale=pin=bt2020:p=bt709:rin=full:t=bt709:r=full,format=rgb24")


def _ffmpeg_tonemap(src_png: Path, dst_png: Path, transfer: str,
                    log: Optional[LogSink] = None) -> None:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(src_png), "-vf", _tonemap_filter(transfer),
           "-frames:v", "1", str(dst_png)]
    res = tools.run_tool(cmd, log=log, timeout=DECODE_TIMEOUT)
    if not _ok(res, dst_png):
        raise ConversionError(tools.tool_error("ffmpeg", res))


def _djxl_tonemap(src: Path, dst_png: Path, log: Optional[LogSink] = None) -> None:
    cmd = ["djxl", f"--display_nits={DEFAULT_TONEMAP_NITS}",
           "--color_space=RGB_D65_SRG_Rel_SRG", "--bits_per_sample=8",
           str(src), str(dst_png)]
    res = tools.run_tool(cmd, log=log, timeout=DECODE_TIMEOUT)
    if not _ok(res, dst_png):
        raise ConversionError(tools.tool_error("djxl", res))


def _copy_exif(src: Path, dst_png: Path, log: Optional[LogSink] = None) -> None:
    """ffmpeg не переносит EXIF — копируем его из исходника (через exiftool)."""
    if tools.which("exiftool") is None:
        return
    try:
        res = tools.run_tool(
            ["exiftool", "-q", "-q", "-overwrite_original",
             "-TagsFromFile", str(src), "-EXIF:all", str(dst_png)],
            log=log, timeout=PROBE_TIMEOUT)
        if res.rc != 0 and log is not None:
            log.warn(f"Не удалось перенести EXIF в '{dst_png.name}': "
                     f"{tools.tail(res.stderr)}")
    except Interrupted:
        raise
    except Exception as exc:
        if log is not None:
            log.warn(f"Не удалось перенести EXIF в '{dst_png.name}': {exc}")


def tonemap_to_srgb_png(src: Path, info: HdrInfo, dst_png: Path,
                        log: Optional[LogSink] = None) -> None:
    """HDR → SDR: 8-бит PNG в sRGB; EXIF исходника сохраняется."""
    if src.suffix.lower() == ".jxl":
        _djxl_tonemap(src, dst_png, log)
        return
    pq_png = fsutil.temp_path_for(dst_png)
    try:
        if info.kind == KIND_ULTRA_HDR:
            uhdr_to_pq_png(src, pq_png, log)
            transfer = "pq"
        else:
            res = tools.run_tool(
                ["magick", str(src), "-depth", "16",
                 "-define", "png:bit-depth=16", str(pq_png)],
                log=log, timeout=DECODE_TIMEOUT)
            if not _ok(res, pq_png):
                raise ConversionError(tools.tool_error("magick", res))
            transfer = info.transfer or "pq"
        _ffmpeg_tonemap(pq_png, dst_png, transfer, log)
    finally:
        pq_png.unlink(missing_ok=True)
    _copy_exif(src, dst_png, log)
