"""Общие файловые помощники: обход, временные файлы, определение APNG."""

from __future__ import annotations

import os
import shutil
import struct
import uuid
from pathlib import Path
from typing import Iterable, Optional

from . import layout, naming

TMP_PREFIX = ".vtmp-"


def is_skip_dir(name: str) -> bool:
    """Служебная/скрытая папка: ignore/logs/trash (в т.ч. с префиксом !NN_)."""
    return layout.is_skip_dir(name)


def iter_files(root: Path, exts: Optional[Iterable[str]] = None,
               skip_substrings: tuple[str, ...] = ()) -> list[Path]:
    """Рекурсивный обход с пропуском служебных (ignore/logs/trash) и скрытых папок."""
    wanted = {e.lower() for e in exts} if exts is not None else None
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not is_skip_dir(d))
        for fn in sorted(filenames):
            if fn.startswith(TMP_PREFIX):
                continue
            if any(sub in fn for sub in skip_substrings):
                continue
            path = Path(dirpath) / fn
            if path.is_symlink() or not path.is_file():
                continue
            if wanted is not None:
                _stem, ext = naming.split_ext(fn)
                if not ext or ext.lower() not in wanted:
                    continue
            out.append(path)
    return out


def temp_path_for(dst: Path) -> Path:
    """Скрытый временный файл в той же папке с тем же расширением, что и dst."""
    return dst.parent / f"{TMP_PREFIX}{os.getpid()}-{uuid.uuid4().hex[:8]}{dst.suffix}"


def trash_target(src: Path, trash_dir: Path) -> Path:
    """Свободный путь в корзине для src (без перезаписи существующих файлов)."""
    trash_dir.mkdir(parents=True, exist_ok=True)
    candidate = trash_dir / src.name
    if not candidate.exists():
        return candidate
    stem, ext = naming.split_ext(src.name)
    counter = 1
    while True:
        name = f"{stem}_{counter}.{ext}" if ext else f"{stem}_{counter}"
        candidate = trash_dir / name
        if not candidate.exists():
            return candidate
        counter += 1


def move_to_trash(src: Path, trash_dir: Path) -> Path:
    """Переместить src в корзину (атомарно на той же ФС, иначе копированием)."""
    dst = trash_target(src, trash_dir)
    try:
        os.replace(src, dst)
    except OSError:
        shutil.move(str(src), str(dst))
    return dst


def remove_or_trash(src: Path, trash_dir: Optional[Path]) -> Optional[Path]:
    """Удалить src или переместить в trash_dir.

    Возвращает путь в корзине либо None, если файл удалён.
    """
    if trash_dir is not None:
        return move_to_trash(src, trash_dir)
    src.unlink()
    return None


def is_animated_png(path: Path) -> bool:
    """Проверка APNG без внешних утилит: наличие чанка acTL до IDAT."""
    try:
        with open(path, "rb") as fh:
            if fh.read(8) != b"\x89PNG\r\n\x1a\n":
                return False
            while True:
                head = fh.read(8)
                if len(head) < 8:
                    return False
                length, ctype = struct.unpack(">I4s", head)
                if ctype == b"acTL":
                    return True
                if ctype in (b"IDAT", b"IEND"):
                    return False
                fh.seek(length + 4, os.SEEK_CUR)
    except OSError:
        return False
