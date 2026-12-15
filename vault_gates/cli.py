"""CLI: разбор аргументов и запуск рабочих папок (drop-box)."""

from __future__ import annotations

import argparse
import signal
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

from . import photos_to_pdf, rename, tools
from .convert import jxl, mkv, opus, webp
from .errors import Interrupted, ToolMissingError, UsageError, VaultGatesError
from .logging_setup import Console, RunLog
from .models import Options, Stats

PIPELINE_ORDER = ["rename", "rename_jxl_opus_mkv", "rename_webp_opus_mkv", "photos_to_PDF"]
PIPELINE_STAGES = {
    "rename": ["rename"],
    "rename_jxl_opus_mkv": ["rename", "jxl", "opus", "mkv"],
    "rename_webp_opus_mkv": ["rename", "webp", "opus", "mkv"],
    "photos_to_PDF": ["pdf"],
}
HAS_MANIFEST = {"rename", "rename_jxl_opus_mkv", "rename_webp_opus_mkv"}


def _parse_duration_hours(text: str) -> float:
    value = text.strip().lower()
    if value.endswith("h"):
        value = value[:-1]
    try:
        return float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"некорректная длительность: {text!r}") from exc


def _parse_date(text: str) -> datetime:
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"некорректная дата (ожидается YYYY-MM-DD): {text!r}") from exc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="main.py",
        description="vault_gates: обработка drop-box папок rename/, rename_jxl_opus_mkv/, "
                    "rename_webp_opus_mkv/, photos_to_PDF/.")
    p.add_argument("folders", nargs="*", metavar="ПАПКА",
                   help="рабочие папки для обработки (по умолчанию все)")
    p.add_argument("-n", "--dry-run", action="store_true", help="показать план, ничего не менять")
    p.add_argument("-j", "--jobs", type=int, default=0, help="параллельных задач (0 = авто)")
    p.add_argument("--keep-source", action="store_true", help="не удалять исходники")
    p.add_argument("--overwrite", action="store_true", help="перезаписывать целевые файлы")
    p.add_argument("--prefix-protect", default="ns_", metavar="PREFIX",
                   help="не переименовывать файлы с префиксом ('' — отключить)")
    p.add_argument("--log-dir", default=None, metavar="DIR", help="каталог логов")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARN", "ERROR"])
    p.add_argument("--no-color", action="store_true", help="отключить цвета")
    p.add_argument("-v", "--verbose", action="store_true", help="подробный вывод")
    p.add_argument("--debug", action="store_true", help="трейсбеки при ошибках")
    # переименование
    p.add_argument("--mark-policy", default="low", choices=["low", "all", "never"])
    p.add_argument("--mark-position", default="suffix", choices=["suffix", "prefix"])
    p.add_argument("--future-skew", type=_parse_duration_hours, default=24.0, metavar="ЧАСЫ",
                   help="порог 'дата из будущего' (по умолчанию 24h)")
    p.add_argument("--min-date", type=_parse_date, default=datetime(1990, 1, 1), metavar="DATE")
    # изображения
    p.add_argument("--lossy", action="store_true", help="кодировать с потерями (jxl/webp)")
    p.add_argument("-q", "--quality", type=int, default=90, metavar="0..100")
    p.add_argument("-d", "--distance", type=float, default=None, metavar="0..25")
    p.add_argument("-e", "--effort", type=int, default=7, metavar="1..10")
    p.add_argument("--no-lossless-jpeg", action="store_true")
    p.add_argument("-z", "--lossless-level", dest="webp_z", type=int, default=6, metavar="0..9")
    p.add_argument("-m", "--method", dest="webp_method", type=int, default=4, metavar="0..6")
    # аудио / видео
    p.add_argument("-b", "--audio-bitrate", default="128k", metavar="RATE")
    p.add_argument("--vbr", default="on", choices=["on", "off", "constrained"])
    p.add_argument("--crf", type=int, default=24, metavar="0..51")
    p.add_argument("--preset", default="medium", metavar="NAME")
    p.add_argument("--no-size-check", action="store_true")
    # photos_to_PDF
    p.add_argument("--pdf-quality", type=int, default=70, metavar="0..100")
    p.add_argument("-r", "--resize", default=None, metavar="WxH")
    p.add_argument("--no-compress", action="store_true")
    return p


def options_from_args(args: argparse.Namespace, root: Path) -> Options:
    log_dir = Path(args.log_dir).resolve() if args.log_dir else (root / "logs")
    return Options(
        dry_run=args.dry_run,
        jobs=args.jobs,
        keep_source=args.keep_source,
        overwrite=args.overwrite,
        prefix_protect=args.prefix_protect,
        log_dir=log_dir,
        log_level=args.log_level,
        no_color=args.no_color,
        verbose=args.verbose,
        debug=args.debug,
        mark_policy=args.mark_policy,
        mark_position=args.mark_position,
        future_skew_hours=args.future_skew,
        min_date=args.min_date,
        lossy=args.lossy,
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

def _ensure_dirs(root: Path, log_dir: Path) -> None:
    for name in PIPELINE_ORDER + ["ignore"]:
        (root / name).mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)


def _resolve_pipelines(root: Path, folders: list[str]) -> list[tuple[str, Path]]:
    if not folders:
        return [(name, root / name) for name in PIPELINE_ORDER]
    result: list[tuple[str, Path]] = []
    for raw in folders:
        if raw in PIPELINE_STAGES:
            path = (root / raw).resolve()
        else:
            path = Path(raw).resolve()
            if path.name not in PIPELINE_STAGES:
                raise UsageError(
                    f"Неизвестная рабочая папка '{raw}'. Допустимые: {', '.join(PIPELINE_ORDER)}")
        result.append((path.name, path))
    return result


def _collect_required(name: str, path: Path, opts: Options) -> set[str]:
    need: set[str] = set()
    for stage in PIPELINE_STAGES[name]:
        if stage == "rename":
            continue
        if stage == "jxl":
            need |= jxl.required_tools(path, opts)
        elif stage == "webp":
            need |= webp.required_tools(path, opts)
        elif stage == "opus":
            need |= opus.required_tools(path, opts)
        elif stage == "mkv":
            need |= mkv.required_tools(path, opts)
        elif stage == "pdf":
            need |= photos_to_pdf.required_tools(path, opts)
    return need


def _run_pipeline(name: str, path: Path, opts: Options, console: Console,
                  log_dir: Path) -> Stats:
    ts = time.strftime("%Y%m%d_%H%M%S")
    log_path = log_dir / f"{name}_{ts}.log"
    manifest_path = None
    if name in HAS_MANIFEST and not opts.dry_run:
        manifest_path = log_dir / f"{name}_{ts}.jsonl"
    log = RunLog(log_path, console, manifest_path=manifest_path, level=opts.log_level)
    total = Stats()
    try:
        log.stage(f"Пайплайн: {name}")
        log.file_info(f"Запуск: {name} ({path})")
        for stage in PIPELINE_STAGES[name]:
            if tools.CANCEL.is_set():
                raise Interrupted()
            if stage == "rename":
                st = rename.run(path, opts, log)
            elif stage == "jxl":
                st = jxl.run(path, opts, log)
            elif stage == "webp":
                st = webp.run(path, opts, log)
            elif stage == "opus":
                st = opus.run(path, opts, log)
            elif stage == "mkv":
                st = mkv.run(path, opts, log)
            elif stage == "pdf":
                st = photos_to_pdf.run(path, opts, log)
            else:  # pragma: no cover
                raise UsageError(f"Неизвестный этап: {stage}")
            total.merge(st)
        log.stat(f"Итого ({name})", total)
        log.info(f"Готово. Лог: {log_path}")
        return total
    except Interrupted:
        log.warn("Получен сигнал, выход.")
        raise
    finally:
        log.close()


def cli_main(root: Path, argv: list[str]) -> int:
    root = Path(root).resolve()
    tools.reset_cancel()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    try:
        opts = options_from_args(args, root)
        log_dir = opts.log_dir or (root / "logs")
        _ensure_dirs(root, log_dir)
        pipelines = _resolve_pipelines(root, args.folders)
    except UsageError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2

    console = Console(no_color=opts.no_color, verbose=opts.verbose)

    missing: dict[str, str] = {}
    for name, path in pipelines:
        for tool_name in sorted(_collect_required(name, path, opts)):
            if tools.which(tool_name) is None:
                missing[tool_name] = tools.package_hint(tool_name)
    if missing:
        parts = [f"{tool} ({hint})" for tool, hint in sorted(missing.items())]
        console.error("Не найдены обязательные утилиты: " + ", ".join(parts))
        return 2

    def _on_signal(signum, frame):
        tools.request_cancel()
        raise Interrupted()

    old_int = signal.signal(signal.SIGINT, _on_signal)
    old_term = signal.signal(signal.SIGTERM, _on_signal)
    total = Stats()
    try:
        for name, path in pipelines:
            total.merge(_run_pipeline(name, path, opts, console, log_dir))
    except Interrupted:
        console.warn("Прерывание. Выход.")
        return 130
    except (ToolMissingError, UsageError, VaultGatesError) as exc:
        console.error(f"Ошибка: {exc}")
        return 2
    except Exception as exc:
        if opts.debug:
            traceback.print_exc()
        console.error(f"Непредвиденная ошибка: {exc}")
        return 2
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)

    return 1 if total.fail else 0

