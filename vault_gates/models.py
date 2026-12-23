"""Модели данных: опции запуска, статистика, догадки о дате."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional


DEFAULT_MAX_JOBS = 4
DEFAULT_LOG_MAX_SIZE = 50_000_000  # байт на один лог-файл (50 МБ); 0 — без лимита
DEFAULT_JXL_DISTANCE = 1.0  # JXL lossy по умолчанию: визуально lossless (d=1)
DEFAULT_WEBP_LOSSY_QUALITY = 90  # WebP lossy по умолчанию (при --lossy без -q)


@dataclass
class Stats:
    ok: int = 0
    skip: int = 0
    fail: int = 0
    bytes_before: int = 0
    bytes_after: int = 0
    deleted: int = 0
    trashed: int = 0

    def merge(self, other: "Stats") -> None:
        self.ok += other.ok
        self.skip += other.skip
        self.fail += other.fail
        self.bytes_before += other.bytes_before
        self.bytes_after += other.bytes_after
        self.deleted += other.deleted
        self.trashed += other.trashed

    def as_dict(self) -> dict[str, int]:
        """Счётчики в виде словаря (для JSONL-лога и сводной таблицы)."""
        return {
            "ok": self.ok,
            "skip": self.skip,
            "fail": self.fail,
            "bytes_before": self.bytes_before,
            "bytes_after": self.bytes_after,
            "deleted": self.deleted,
            "trashed": self.trashed,
        }


@dataclass
class StageSummary:
    """Итог одного этапа: подпись, счётчики и длительность."""

    label: str
    stats: Stats
    sec: float = 0.0


@dataclass
class PipelineSummary:
    """Итог одного пайплайна: счётчики, этапы, длительность и путь к логу."""

    name: str
    folder: Path
    stats: Stats
    stages: list[StageSummary] = field(default_factory=list)
    sec: float = 0.0
    log_path: Optional[Path] = None


def disposal_note(stats: Stats) -> str:
    """Человекочитаемая сводка: что стало с исходниками."""
    parts = []
    if stats.deleted:
        parts.append(f"удалено {stats.deleted}")
    if stats.trashed:
        parts.append(f"в корзину {stats.trashed}")
    return ", ".join(parts)


@dataclass
class DateGuess:
    dt: datetime
    ms: Optional[int] = None
    source: str = ""
    warnings: list[str] = field(default_factory=list)


@dataclass
class Options:
    # общие
    dry_run: bool = False
    jobs: int = 0
    keep_source: bool = False
    overwrite: bool = False
    trash_dir: Optional[Path] = None
    prefix_protect: str = "ns_"
    log_dir: Optional[Path] = None
    log_level: str = "INFO"
    log_tool_output: str = "short"  # short | full
    log_max_size: int = DEFAULT_LOG_MAX_SIZE  # лимит размера одного лог-файла, байт (обрезка хвоста)
    log_format: str = "text"  # text | jsonl
    table_style: str = "auto"  # auto | box | light | ascii | plain
    no_color: bool = False
    verbose: bool = False
    quiet: bool = False
    debug: bool = False
    # этап переименования
    mark_policy: str = "low"
    mark_position: str = "suffix"
    future_skew_hours: float = 24.0
    min_date: datetime = field(default_factory=lambda: datetime(1990, 1, 1))
    # изображения
    jxl_lossy: bool = True  # JPEG XL по умолчанию кодируется с потерями (d=1)
    webp_lossy: bool = False  # WebP по умолчанию без потерь
    quality: Optional[int] = None  # явный -q; None — дефолт этапа
    distance: Optional[float] = None  # явный -d; None — дефолт JXL (d=1)
    effort: int = 7
    no_lossless_jpeg: bool = False
    webp_z: int = 6
    webp_method: int = 4
    # аудио / видео
    audio_bitrate: str = "128k"
    vbr: str = "on"
    crf: int = 24
    preset: str = "medium"
    no_size_check: bool = False
    # photos_to_PDF
    pdf_quality: int = 70
    resize: Optional[str] = None
    no_compress: bool = False

    def effective_jobs(self) -> int:
        if self.jobs > 0:
            return self.jobs
        return min(os.cpu_count() or DEFAULT_MAX_JOBS, DEFAULT_MAX_JOBS)
