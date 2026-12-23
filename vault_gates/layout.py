"""Схема рабочих папок drop-box: пронумерованные имена и соответствие пайплайнам."""

from __future__ import annotations

import re
from typing import Optional

FOLDER_IGNORE = "!00_ignore"
FOLDER_RENAME_JXL = "!01_rename_jxl_opus_mkv"
FOLDER_RENAME_WEBP = "!02_rename_webp_opus_mkv"
FOLDER_RENAME = "!03_rename"
FOLDER_PHOTOS_PDF = "!04_photos_to_PDF"
FOLDER_JPEG_SORT = "!05_jpeg_sort"
FOLDER_RENAME_ADD = "!06_rename_add_~"
FOLDER_RENAME_REMOVE = "!07_rename_remove_~"
FOLDER_TRASH = "!98_trash"
FOLDER_LOGS = "!99_logs"

# Корзины раскладки внутри папки пайплайна jpeg_sort
JPEG_SORT_BUCKETS = ("with_exif", "without_exif", "not_jxl")

# Файл межпроцессной блокировки запуска (в корне drop-box, скрытый)
LOCK_FILE = ".vault_gates.lock"

# Порядок папок в проводнике (по алфавиту с префиксом !NN_)
NUMBERED_DIRS = (
    FOLDER_IGNORE,
    FOLDER_RENAME_JXL,
    FOLDER_RENAME_WEBP,
    FOLDER_RENAME,
    FOLDER_PHOTOS_PDF,
    FOLDER_JPEG_SORT,
    FOLDER_RENAME_ADD,
    FOLDER_RENAME_REMOVE,
    FOLDER_TRASH,
    FOLDER_LOGS,
)

# логическое имя пайплайна -> физическая папка
PIPELINE_DIRS: dict[str, str] = {
    "rename": FOLDER_RENAME,
    "rename_jxl_opus_mkv": FOLDER_RENAME_JXL,
    "rename_webp_opus_mkv": FOLDER_RENAME_WEBP,
    "photos_to_PDF": FOLDER_PHOTOS_PDF,
    "jpeg_sort": FOLDER_JPEG_SORT,
    "rename_add_~": FOLDER_RENAME_ADD,
    "rename_remove_~": FOLDER_RENAME_REMOVE,
}

# короткие алиасы для CLI (без учёта регистра)
_PIPELINE_ALIASES = {
    "rename_jxl": "rename_jxl_opus_mkv",
    "rename_webp": "rename_webp_opus_mkv",
    "photos_to_pdf": "photos_to_PDF",
    "jpeg": "jpeg_sort",
    "jpegsort": "jpeg_sort",
    "rename_add": "rename_add_~",
    "rename_remove": "rename_remove_~",
    "add": "rename_add_~",
    "remove": "rename_remove_~",
}

_LOOKUP: dict[str, str] = {}
for _logical, _folder in PIPELINE_DIRS.items():
    _LOOKUP[_logical.lower()] = _logical
    _LOOKUP[_folder.lower()] = _logical
for _alias, _logical in _PIPELINE_ALIASES.items():
    _LOOKUP[_alias.lower()] = _logical


def resolve_pipeline(name: str) -> Optional[str]:
    """Логическое имя пайплайна по имени/алиасу/физической папке (или None)."""
    return _LOOKUP.get(name.strip().lower())


_NUMBER_PREFIX_RE = re.compile(r"^!\d+[ _]?")
_SERVICE_DIRS = {"ignore", "logs", "trash"}


def strip_number_prefix(name: str) -> str:
    """Убрать префикс вида `!00_` из имени папки."""
    return _NUMBER_PREFIX_RE.sub("", name, count=1)


def is_skip_dir(name: str) -> bool:
    """Служебная/скрытая папка, которую обход пропускает на любой глубине."""
    if not name or name.startswith("."):
        return True
    base = strip_number_prefix(name).strip().lower()
    return base in _SERVICE_DIRS
