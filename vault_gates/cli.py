"""CLI: разбор аргументов и запуск рабочих папок (drop-box)."""

from __future__ import annotations

import argparse
import re
import signal
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import (__version__, context, fsutil, hdr, jpeg_sort, layout, lock, naming,
               photos_to_pdf, rename, tools, uncertainty)
from .convert import jxl, mkv, opus, webp
from .errors import Interrupted, ToolMissingError, UsageError, VaultGatesError
from .console import Console
from .runlog import RunLog, cleanup_legacy_logs
from .models import (DEFAULT_JXL_DISTANCE, DEFAULT_WEBP_LOSSY_QUALITY, Options,
                     PipelineSummary, Stats, disposal_note)

# Порядок выполнения по умолчанию — как нумерация рабочих папок (!01 … !07):
# !03_rename (пайплайн rename) выполняется третьим.
PIPELINE_ORDER = ["rename_jxl_opus_mkv", "rename_webp_opus_mkv", "rename", "photos_to_PDF",
                  "jpeg_sort", "rename_add_~", "rename_remove_~"]
PIPELINE_STAGES = {
    "rename": ["rename"],
    "rename_jxl_opus_mkv": ["rename", "jxl", "opus", "mkv"],
    "rename_webp_opus_mkv": ["rename", "webp", "opus", "mkv"],
    "photos_to_PDF": ["pdf"],
    "jpeg_sort": ["jxl_restore", "sort_photos"],
    "rename_add_~": ["add_mark"],
    "rename_remove_~": ["remove_mark"],
}
HAS_MANIFEST = {"rename", "rename_jxl_opus_mkv", "rename_webp_opus_mkv",
                "rename_add_~", "rename_remove_~"}

_IMAGE_PIPELINES = {"rename_jxl_opus_mkv", "rename_webp_opus_mkv"}
_RENAME_PIPELINES = {"rename", *_IMAGE_PIPELINES}
_MARK_POSITION_PIPELINES = _RENAME_PIPELINES | {"rename_add_~"}
_PDF_PIPELINE = "photos_to_PDF"
_JPEG_SORT_PIPELINE = "jpeg_sort"
_REDIRECT_PIPELINES = _IMAGE_PIPELINES | {_PDF_PIPELINE, _JPEG_SORT_PIPELINE}
_MARK_STAGES = {"rename", "add_mark", "remove_mark"}

# dest из argparse -> (название опции, пайплайны, где она применяется)
OPTION_USAGE: dict[str, tuple[str, set[str]]] = {
    "lossy": ("--lossy", _IMAGE_PIPELINES),
    "lossless": ("--lossless", _IMAGE_PIPELINES),
    "quality": ("-q/--quality", _IMAGE_PIPELINES),
    "distance": ("-d/--distance", {"rename_jxl_opus_mkv"}),
    "effort": ("-e/--effort", _IMAGE_PIPELINES),
    "no_lossless_jpeg": ("--no-lossless-jpeg", {"rename_jxl_opus_mkv"}),
    "webp_z": ("-z/--lossless-level", {"rename_webp_opus_mkv"}),
    "webp_method": ("-m/--method", {"rename_webp_opus_mkv"}),
    "mark_policy": ("--mark-policy", _RENAME_PIPELINES),
    "mark_position": ("--mark-position", _MARK_POSITION_PIPELINES),
    "future_skew": ("--future-skew", _RENAME_PIPELINES),
    "min_date": ("--min-date", _RENAME_PIPELINES),
    "audio_bitrate": ("-b/--audio-bitrate", _IMAGE_PIPELINES),
    "vbr": ("--vbr", _IMAGE_PIPELINES),
    "crf": ("--crf", _IMAGE_PIPELINES),
    "preset": ("--preset", _IMAGE_PIPELINES),
    "no_size_check": ("--no-size-check", _IMAGE_PIPELINES),
    "pdf_quality": ("--pdf-quality", {_PDF_PIPELINE}),
    "resize": ("-r/--resize", {_PDF_PIPELINE}),
    "no_compress": ("--no-compress", {_PDF_PIPELINE}),
    "overwrite": ("--overwrite", _REDIRECT_PIPELINES),
    "trash": ("--trash", _REDIRECT_PIPELINES),
    "trash_dir": ("--trash-dir", _REDIRECT_PIPELINES),
}


_DEFAULT_ARGS: argparse.Namespace | None = None


def _default_args() -> argparse.Namespace:
    """Дефолтные значения парсера (считаются один раз на процесс)."""
    global _DEFAULT_ARGS
    if _DEFAULT_ARGS is None:
        _DEFAULT_ARGS = build_parser().parse_args([])
    return _DEFAULT_ARGS


def _warn_irrelevant_options(pipelines: list[tuple[str, Path]],
                             args: argparse.Namespace, console: Console) -> None:
    """Предупредить об опциях, которые не применяются к выбранным папкам."""
    selected = {name for name, _path in pipelines}
    defaults = vars(_default_args())
    for dest, (title, applicable) in sorted(OPTION_USAGE.items()):
        if selected & applicable:
            continue
        if getattr(args, dest, None) != defaults.get(dest):
            console.warn(f"Опция {title} не применяется к выбранным папкам — игнорируется")


def _image_jxl_plan(opts: Options) -> str:
    """Описание кодирования этапа JPEG XL (для стартовой сводки)."""
    if opts.jxl_lossy:
        if opts.distance is not None:
            setting = f"d={opts.distance:g}"
        elif opts.quality is not None:
            setting = f"q={opts.quality}"
        else:
            setting = f"d={DEFAULT_JXL_DISTANCE:g}"
        return (f"изображения → JPEG XL: с потерями, {setting}, effort {opts.effort}; "
                "HDR: Ultra HDR → HDR-JXL (Rec.2100 PQ)")
    if opts.no_lossless_jpeg:
        return (f"изображения → JPEG XL: без потерь, пиксельный "
                f"(d=0, effort {opts.effort}); "
                "HDR: Ultra HDR → HDR-JXL (Rec.2100 PQ)")
    return (f"изображения → JPEG XL: без потерь "
            f"(JPEG — lossless-транскод, остальные — d=0, effort {opts.effort}); "
            "HDR: Ultra HDR — lossless JPEG-транскод")


def _image_webp_plan(opts: Options) -> str:
    """Описание кодирования этапа WebP (для стартовой сводки)."""
    if opts.webp_lossy:
        quality = (opts.quality if opts.quality is not None
                   else DEFAULT_WEBP_LOSSY_QUALITY)
        return (f"изображения → WebP: с потерями, q={quality}, "
                f"method {opts.webp_method}; HDR → SDR: тонмаппинг (предупреждение)")
    return (f"изображения → WebP: без потерь, z={opts.webp_z}; "
            "HDR → SDR: тонмаппинг (предупреждение)")


def _pdf_plan(opts: Options) -> str:
    """Описание сборки PDF (для стартовой сводки)."""
    if opts.no_compress:
        return "фото → PDF: без потерь (img2pdf); HDR → SDR: тонмаппинг (предупреждение)"
    text = f"фото → PDF: JPEG quality {opts.pdf_quality}"
    if opts.resize:
        text += f", ресайз до {opts.resize}"
    return text + "; HDR → SDR: тонмаппинг (предупреждение)"


# этап -> описание того, что и как кодируется (стартовая сводка, шапка лога)
_STAGE_DESCRIBERS: dict[str, Callable[[Options], str]] = {
    "rename": lambda opts: "переименование",
    "jxl": _image_jxl_plan,
    "webp": _image_webp_plan,
    "opus": lambda opts: f"аудио → Opus: {opts.audio_bitrate}, VBR {opts.vbr}",
    "mkv": lambda opts: (f"видео → MKV: HEVC crf {opts.crf}, preset {opts.preset}, "
                         f"аудио Opus {opts.audio_bitrate}"),
    "pdf": _pdf_plan,
    "jxl_restore": lambda opts: ("JPEG XL → JPEG: восстановление из битстрима "
                                 "(неудачные остаются .jxl)"),
    "sort_photos": lambda opts: ("сортировка фото: с EXIF → with_exif, "
                                 "без EXIF → without_exif, остальное → not_jxl"),
    "add_mark": lambda opts: "маркер ~: добавить (кодирования нет)",
    "remove_mark": lambda opts: "маркер ~: снять (кодирования нет)",
}


def describe_stage_plan(name: str, opts: Options) -> str:
    """Что и в каком качестве кодирует пайплайн (стартовая сводка, шапка лога)."""
    parts: list[str] = []
    for stage in PIPELINE_STAGES[name]:
        describer = _STAGE_DESCRIBERS.get(stage)
        parts.append(describer(opts) if describer is not None else stage)
    if parts == ["переименование"]:
        return "переименование (кодирования нет)"
    return "; ".join(parts) if parts else "кодирования нет"


def startup_banner(pipelines: list[tuple[str, Path]], opts: Options) -> list[str]:
    """Строки стартовой сводки: выбранные пайплайны и параметры кодирования."""
    lines = ["Что и как кодируется:"]
    for name, path in pipelines:
        lines.append(f"  {path.name}: {describe_stage_plan(name, opts)}")
    return lines


def _parse_duration_hours(text: str) -> float:
    value = text.strip().lower()
    if value.endswith("h"):
        value = value[:-1]
    try:
        hours = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"некорректная длительность: {text!r}") from exc
    if hours < 0:
        raise argparse.ArgumentTypeError(f"длительность не может быть отрицательной: {text!r}")
    return hours


def _parse_date(text: str) -> datetime:
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"некорректная дата (ожидается YYYY-MM-DD): {text!r}") from exc


def _int_range(lo: int, hi: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"ожидается целое число: {text!r}") from exc
        if not lo <= value <= hi:
            raise argparse.ArgumentTypeError(f"ожидается {lo}..{hi}, получено {value}")
        return value
    return parse


def _float_range(lo: float, hi: float) -> Callable[[str], float]:
    def parse(text: str) -> float:
        try:
            value = float(text)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"ожидается число: {text!r}") from exc
        if not lo <= value <= hi:
            raise argparse.ArgumentTypeError(f"ожидается {lo}..{hi}, получено {value}")
        return value
    return parse


_RESIZE_RE = re.compile(r"^\d+[xX]\d+$")
_SIZE_RE = re.compile(r"^(?P<num>\d+(?:\.\d+)?)(?P<unit>[kmg]?)b?$", re.IGNORECASE)
_SIZE_UNITS = {"": 1, "k": 1_000, "m": 1_000_000, "g": 1_000_000_000}


def _parse_resize(text: str) -> str:
    value = text.strip()
    if not _RESIZE_RE.match(value):
        raise argparse.ArgumentTypeError(f"некорректный размер (ожидается WxH): {text!r}")
    return value


def _parse_size(text: str) -> int:
    """Размер в байтах: число с суффиксом K/M/G (десятичные) или без него."""
    value = text.strip().lower()
    match = _SIZE_RE.match(value)
    if not match:
        raise argparse.ArgumentTypeError(
            f"некорректный размер (ожидается, например, 50M, 512K, 1G или байты): {text!r}")
    return int(float(match.group("num")) * _SIZE_UNITS[match.group("unit")])


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python3 -m vault_gates",
        description="vault_gates: обработка drop-box папок "
                    f"{layout.FOLDER_RENAME_JXL}/, {layout.FOLDER_RENAME_WEBP}/, "
                    f"{layout.FOLDER_RENAME}/, {layout.FOLDER_PHOTOS_PDF}/, "
                    f"{layout.FOLDER_JPEG_SORT}/, "
                    f"{layout.FOLDER_RENAME_ADD}/, {layout.FOLDER_RENAME_REMOVE}/.")
    p.add_argument("folders", nargs="*", metavar="ПАПКА",
                   help="рабочие папки для обработки (по умолчанию все)")
    p.add_argument("-n", "--dry-run", action="store_true", help="показать план, ничего не менять")
    p.add_argument("-j", "--jobs", type=_int_range(0, 32), default=0,
                   help="параллельных задач (0 = авто, не более 4)")
    p.add_argument("--keep-source", action="store_true", help="не удалять исходники")
    p.add_argument("--overwrite", action="store_true",
                   help="перезаписывать целевые файлы (этап переименования не перезаписывает никогда)")
    p.add_argument("--trash", action="store_true",
                   help="перемещать исходники в корзину <root>/!98_trash вместо удаления")
    p.add_argument("--trash-dir", default=None, metavar="DIR",
                   help="каталог корзины (включает --trash)")
    p.add_argument("--prefix-protect", default="ns_", metavar="PREFIX",
                   help="не переименовывать файлы с префиксом ('' — отключить)")
    p.add_argument("--log-dir", default=None, metavar="DIR", help="каталог логов")
    p.add_argument("--log-level", type=str.upper, default="INFO",
                   choices=["DEBUG", "INFO", "WARN", "ERROR"])
    p.add_argument("--log-format", choices=["text", "jsonl"], default="text",
                   help="формат лог-файла: text — строки [дата] [уровень] сообщение, "
                        "jsonl — по одному JSON-объекту на строку")
    p.add_argument("--log-tool-output", choices=["short", "full"], default="short",
                   help="вывод утилит в логе: short — обрезка успешных вызовов, "
                        "full — целиком (при ошибках всегда целиком)")
    p.add_argument("--log-max-size", type=_parse_size, default="50M", metavar="SIZE",
                   help="лимит размера одного лог-файла (например 50M, 512K; "
                        "при превышении старые записи обрезаются; "
                        "0 — без лимита; по умолчанию 50M)")
    p.add_argument("--no-color", action="store_true", help="отключить цвета")
    p.add_argument("--table-style", choices=["auto", "box", "light", "ascii", "plain"],
                   default="auto",
                   help="стиль итоговых таблиц: auto — рамки только в UTF-8 терминале, "
                        "plain — без рамок (удобно для пайпов)")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="подробный вывод: построчные результаты и вызовы утилит в консоли")
    p.add_argument("--quiet", action="store_true",
                   help="тихий режим: только предупреждения и ошибки (без прогресса и итогов)")
    p.add_argument("--debug", action="store_true", help="трейсбеки при ошибках")
    p.add_argument("--version", action="version", version=f"vault_gates {__version__}")
    # переименование
    p.add_argument("--mark-policy", default="low", choices=["low", "all", "never"])
    p.add_argument("--mark-position", default="suffix", choices=["suffix", "prefix"])
    p.add_argument("--future-skew", type=_parse_duration_hours, default=24.0, metavar="ЧАСЫ",
                   help="порог 'дата из будущего' (по умолчанию 24h)")
    p.add_argument("--min-date", type=_parse_date, default=datetime(1990, 1, 1), metavar="DATE")
    # изображения
    image_lossy = p.add_mutually_exclusive_group()
    image_lossy.add_argument("--lossy", action="store_true",
                             help="кодировать WebP тоже с потерями "
                                  "(JXL уже с потерями d=1 по умолчанию)")
    image_lossy.add_argument("--lossless", action="store_true",
                             help="кодировать изображения без потерь "
                                  "(отключает потери JXL)")
    p.add_argument("-q", "--quality", type=_int_range(0, 100), default=None, metavar="0..100",
                   help="качество с потерями (WebP: по умолчанию 90; "
                        "JXL: маппится в distance)")
    p.add_argument("-d", "--distance", type=_float_range(0.0, 25.0), default=None, metavar="0..25",
                   help="визуальная дистанция JXL (по умолчанию 1)")
    p.add_argument("-e", "--effort", type=_int_range(1, 10), default=7, metavar="1..10")
    p.add_argument("--no-lossless-jpeg", action="store_true")
    p.add_argument("-z", "--lossless-level", dest="webp_z",
                   type=_int_range(0, 9), default=6, metavar="0..9")
    p.add_argument("-m", "--method", dest="webp_method",
                   type=_int_range(0, 6), default=4, metavar="0..6")
    # аудио / видео
    p.add_argument("-b", "--audio-bitrate", default="128k", metavar="RATE")
    p.add_argument("--vbr", default="on", choices=["on", "off", "constrained"])
    p.add_argument("--crf", type=_int_range(0, 51), default=24, metavar="0..51")
    p.add_argument("--preset", default="medium", metavar="NAME")
    p.add_argument("--no-size-check", action="store_true")
    # photos_to_PDF
    p.add_argument("--pdf-quality", type=_int_range(0, 100), default=70, metavar="0..100")
    p.add_argument("-r", "--resize", type=_parse_resize, default=None, metavar="WxH")
    p.add_argument("--no-compress", action="store_true")
    return p


def script_main() -> int:
    """Точка входа `python3 -m vault_gates` и скрипта `vault-gates`: корень — cwd."""
    return cli_main(Path.cwd(), sys.argv[1:])


def options_from_args(args: argparse.Namespace, root: Path) -> Options:
    log_dir = Path(args.log_dir).resolve() if args.log_dir else (root / layout.FOLDER_LOGS)
    if args.trash or args.trash_dir is not None:
        trash_dir: Path | None = (Path(args.trash_dir).resolve()
                                  if args.trash_dir else (root / layout.FOLDER_TRASH))
    else:
        trash_dir = None
    return Options(
        dry_run=args.dry_run,
        jobs=args.jobs,
        keep_source=args.keep_source,
        overwrite=args.overwrite,
        trash_dir=trash_dir,
        prefix_protect=args.prefix_protect,
        log_dir=log_dir,
        log_level=args.log_level,
        log_format=args.log_format,
        log_tool_output=args.log_tool_output,
        log_max_size=args.log_max_size,
        table_style=args.table_style,
        no_color=args.no_color,
        verbose=args.verbose,
        quiet=args.quiet,
        debug=args.debug,
        mark_policy=args.mark_policy,
        mark_position=args.mark_position,
        future_skew_hours=args.future_skew,
        min_date=args.min_date,
        jxl_lossy=not args.lossless,
        webp_lossy=args.lossy,
        quality=args.quality,
        distance=args.distance,
        effort=args.effort,
        no_lossless_jpeg=args.no_lossless_jpeg,
        webp_z=args.webp_z,
        webp_method=args.webp_method,
        audio_bitrate=args.audio_bitrate,
        vbr=args.vbr,
        crf=args.crf,
        preset=args.preset,
        no_size_check=args.no_size_check,
        pdf_quality=args.pdf_quality,
        resize=args.resize,
        no_compress=args.no_compress,
    )

def _ensure_dirs(root: Path, log_dir: Path, create_workdirs: bool = True) -> None:
    if create_workdirs:
        for name in PIPELINE_ORDER:
            (root / layout.PIPELINE_DIRS[name]).mkdir(parents=True, exist_ok=True)
        (root / layout.FOLDER_IGNORE).mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)


def _resolve_pipelines(root: Path, folders: list[str]) -> list[tuple[str, Path]]:
    if not folders:
        return [(name, root / layout.PIPELINE_DIRS[name]) for name in PIPELINE_ORDER]
    result: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    for raw in folders:
        logical = layout.resolve_pipeline(raw)
        if logical is not None:
            path = (root / layout.PIPELINE_DIRS[logical]).resolve()
        else:
            path = Path(raw).resolve()
            logical = layout.resolve_pipeline(path.name)
            if logical is None:
                allowed = ", ".join(layout.PIPELINE_DIRS[n] for n in PIPELINE_ORDER)
                raise UsageError(
                    f"Неизвестная рабочая папка '{raw}'. Допустимые: {allowed}")
        if path in seen:
            continue
        seen.add(path)
        result.append((logical, path))
    return result


_MEDIA_STAGES = {"jxl": jxl, "webp": webp, "opus": opus, "mkv": mkv}

# этап -> функция запуска (диспетчер пайплайна)
_STAGE_RUNNERS: dict[str, Callable[[Path, Options, RunLog], Stats]] = {
    "rename": rename.run,
    "jxl": jxl.run,
    "webp": webp.run,
    "opus": opus.run,
    "mkv": mkv.run,
    "pdf": photos_to_pdf.run,
    "jxl_restore": jpeg_sort.run_restore,
    "sort_photos": jpeg_sort.run_sort,
    "add_mark": uncertainty.run_add,
    "remove_mark": uncertainty.run_remove,
}


def _collect_required(name: str, path: Path, opts: Options) -> set[str]:
    """Утилиты (и hdr.UHDR_CAPABILITY), нужные пайплайну для pre-flight."""
    need: set[str] = set()
    stages = [s for s in PIPELINE_STAGES[name] if s not in _MARK_STAGES]
    if not stages:
        return need
    if "pdf" in stages:
        need |= photos_to_pdf.required_tools(path, opts)
    if name == _JPEG_SORT_PIPELINE:
        need |= jpeg_sort.required_tools(path, opts)
    media_stages = [s for s in stages if s in _MEDIA_STAGES]
    if not media_stages:
        return need
    # один обход каталога на пайплайн вместо отдельного discover для каждого этапа
    all_files = fsutil.iter_files(path)
    for stage in media_stages:
        mod = _MEDIA_STAGES[stage]
        stage_files = [p for p in all_files
                       if naming.split_ext(p.name)[1].lower() in mod.INPUT_EXTS]
        need |= mod.required_tools(path, opts, files=stage_files)
    return need


def _run_pipeline(name: str, path: Path, opts: Options, console: Console,
                  log_dir: Path) -> PipelineSummary:
    # фиксированные имена: запуски дописываются в один файл на пайплайн
    log_path = log_dir / f"{name}.log"
    manifest_path = None
    if name in HAS_MANIFEST and not opts.dry_run:
        manifest_path = log_dir / f"{name}.jsonl"
    log = RunLog(log_path, console, manifest_path=manifest_path, level=opts.log_level,
                 tool_output_full=opts.log_tool_output == "full",
                 max_bytes=opts.log_max_size, log_format=opts.log_format)
    total = Stats()
    try:
        log.begin_pipeline(name, path, opts, encoding=describe_stage_plan(name, opts))
        for stage in PIPELINE_STAGES[name]:
            if context.current().cancelled:
                raise Interrupted()
            runner_fn = _STAGE_RUNNERS.get(stage)
            if runner_fn is None:  # pragma: no cover
                raise UsageError(f"Неизвестный этап: {stage}")
            total.merge(runner_fn(path, opts, log))
        log.file_stat(f"Итого ({name})", total)
        sec = log.elapsed()
        summary = PipelineSummary(name=name, folder=path, stats=total,
                                  stages=list(log.stages), sec=sec, log_path=log_path)
        console.pipeline_table(summary)
        log.info(f"Готово за {sec:.1f} с. Лог: {log_path}")
        return summary
    except Interrupted:
        log.warn("Получен сигнал, выход.")
        raise
    finally:
        log.close()


def cli_main(root: Path, argv: list[str]) -> int:
    """Точка входа CLI: каждый запуск получает собственный RunContext."""
    previous = context.install(context.RunContext())
    try:
        return _cli_main(Path(root).resolve(), argv)
    finally:
        context.install(previous)


def _cli_main(root: Path, argv: list[str]) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    console = Console(no_color=args.no_color, verbose=args.verbose, quiet=args.quiet,
                      table_style=args.table_style)

    # Один активный запуск на корень drop-box: второй запуск (в т.ч. по клику)
    # не должен трогать те же файлы, пока работает первый.
    run_lock = lock.RunLock(root / layout.LOCK_FILE)
    try:
        acquired = run_lock.acquire()
    except OSError as exc:
        console.error(f"не удалось создать файл блокировки '{run_lock.path}': {exc}")
        return 2
    if not acquired:
        pid = lock.read_pid(run_lock.path)
        suffix = f" (pid {pid})" if pid is not None else ""
        console.error(f"vault_gates уже выполняется для '{root}'{suffix}. "
                      "Дождитесь завершения предыдущего запуска.")
        return 2
    try:
        return _run_cli(root, args, console)
    finally:
        run_lock.release()


def _run_cli(root: Path, args: argparse.Namespace, console: Console) -> int:
    try:
        opts = options_from_args(args, root)
        log_dir = opts.log_dir or (root / layout.FOLDER_LOGS)
        _ensure_dirs(root, log_dir, create_workdirs=not opts.dry_run)
        pipelines = _resolve_pipelines(root, args.folders)
    except UsageError as exc:
        console.error(str(exc))
        return 2

    missing: dict[str, str] = {}
    problems: list[str] = []
    for name, path in pipelines:
        need = _collect_required(name, path, opts)
        names, needs_uhdr = hdr.split_capabilities(need)
        for tool_name in names:
            if tools.which(tool_name) is None:
                missing[tool_name] = tools.package_hint(tool_name)
        # поддержка Ultra HDR — не отдельная утилита, а возможность magick:
        # проверяем до начала работы, чтобы этап rename не прошёл впустую
        if needs_uhdr and "magick" not in missing:
            try:
                hdr.require_uhdr_support()
            except ToolMissingError as exc:
                if str(exc) not in problems:
                    problems.append(str(exc))
    if missing:
        parts = [f"{tool} ({hint})" for tool, hint in sorted(missing.items())]
        console.error("Не найдены обязательные утилиты: " + ", ".join(parts))
        return 2
    for message in problems:
        console.error(message)
    if problems:
        return 2

    _warn_irrelevant_options(pipelines, args, console)

    for line in startup_banner(pipelines, opts):
        console.info(line)

    # устаревшие пофайловые логи старых запусков удаляются до начала записи
    cleanup_legacy_logs(log_dir, PIPELINE_ORDER)

    def _on_signal(signum, frame):
        # только выставляем флаг: raise из обработчика сигнала может
        # прервать код в произвольной точке (запись лога, os.link->os.unlink и т.п.)
        context.current().request_cancel()

    old_int = signal.signal(signal.SIGINT, _on_signal)
    old_term = signal.signal(signal.SIGTERM, _on_signal)
    # ограничение числа одновременно работающих внешних процессов
    context.current().set_process_limit(opts.effective_jobs())
    total = Stats()
    summaries: list[PipelineSummary] = []
    started = time.monotonic()
    try:
        for name, path in pipelines:
            if context.current().cancelled:
                raise Interrupted()
            summary = _run_pipeline(name, path, opts, console, log_dir)
            summaries.append(summary)
            total.merge(summary.stats)
    except Interrupted:
        console.warn("Прерывание. Выход.")
        return 130
    except (ToolMissingError, UsageError, VaultGatesError) as exc:
        console.error(str(exc))
        return 2
    except Exception as exc:
        if opts.debug:
            traceback.print_exc()
        console.error(f"непредвиденное исключение: {exc}")
        return 2
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)

    console.summary(summaries, time.monotonic() - started)
    disposed = disposal_note(total)
    if disposed:
        console.info("  исходники: " + disposed)
    return 1 if total.fail else 0

