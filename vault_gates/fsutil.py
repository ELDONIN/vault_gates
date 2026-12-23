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


def _is_regular_file(path: Path, skip_substrings: tuple[str, ...] = ()) -> bool:
    """Обычный файл (не симлинк, не каталог); временные и служебные имена пропускаются."""
    if path.name.startswith(TMP_PREFIX):
        return False
    if any(sub in path.name for sub in skip_substrings):
        return False
    return not path.is_symlink() and path.is_file()


def iter_files(root: Path, exts: Optional[Iterable[str]] = None,
               skip_substrings: tuple[str, ...] = (),
               exclude_dirs: tuple[str, ...] = ()) -> list[Path]:
    """Рекурсивный обход с пропуском служебных (ignore/logs/trash) и скрытых папок.

    exclude_dirs — дополнительные имена каталогов, которые не обходятся
    (например, корзины раскладки `with_exif`/`without_exif`/`not_jxl`).
    """
    wanted = {e.lower() for e in exts} if exts is not None else None
    excluded = set(exclude_dirs)
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if not is_skip_dir(d) and d not in excluded)
        for fn in sorted(filenames):
            path = Path(dirpath) / fn
            if not _is_regular_file(path, skip_substrings):
                continue
            if wanted is not None:
                _stem, ext = naming.split_ext(fn)
                if not ext or ext.lower() not in wanted:
                    continue
            out.append(path)
    return out


def iter_dir_files(directory: Path) -> list[Path]:
    """Обычные файлы одного каталога (без рекурсии, временных и симлинков)."""
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    return [path for path in entries if _is_regular_file(path)]


def iter_subdirs(root: Path, exclude_dirs: tuple[str, ...] = ()) -> list[Path]:
    """Все подкаталоги root рекурсивно (служебные и скрытые пропускаются)."""
    excluded = set(exclude_dirs)
    out: list[Path] = []
    for dirpath, dirnames, _filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if not is_skip_dir(d) and d not in excluded)
        for name in dirnames:
            out.append(Path(dirpath) / name)
    return out


def path_key(path: Path) -> str:
    """Ключ пути для множеств «занятых» целей (abspath + normcase)."""
    return os.path.normcase(os.path.abspath(str(path)))


def free_name(dst: Path, taken: Optional[set[str]] = None, *,
              pad: int = 3, counter_start: int = 1) -> Path:
    """Свободное имя в каталоге dst: `<stem>_001<ext>`, … (без перезаписи).

    taken — множество ключей (`path_key`) уже занятых путей. Имя считается
    свободным, если ни один ключ не занят и файл ещё не существует на диске.
    """
    keys = taken if taken is not None else set()
    if path_key(dst) not in keys and not dst.exists():
        return dst
    stem, ext = naming.split_ext(dst.name)
    counter = counter_start
    while counter < 1_000_000:
        number = f"{counter:0{pad}d}" if pad > 0 else str(counter)
        name = f"{stem}_{number}.{ext}" if ext else f"{stem}_{number}"
        candidate = dst.parent / name
        if path_key(candidate) not in keys and not candidate.exists():
            return candidate
        counter += 1
    return dst


def temp_path_for(dst: Path) -> Path:
    """Скрытый временный файл в той же папке с тем же расширением, что и dst."""
    return dst.parent / f"{TMP_PREFIX}{os.getpid()}-{uuid.uuid4().hex[:8]}{dst.suffix}"


def trash_target(src: Path, trash_dir: Path) -> Path:
    """Зарезервировать свободное имя в корзине для src (без перезаписи).

    Имя занимается атомарно (`O_CREAT|O_EXCL`), поэтому параллельные потоки
    с одноимёнными исходниками из разных папок не выберут один и тот же путь.
    Возвращается созданный файл-заготовка: вызывающий код заменяет его
    переносом (`move_to_trash`), а при сбое — удаляет.
    """
    trash_dir.mkdir(parents=True, exist_ok=True)
    stem, ext = naming.split_ext(src.name)
    counter = 0
    while True:
        if counter == 0:
            name = src.name
        elif ext:
            name = f"{stem}_{counter}.{ext}"
        else:
            name = f"{stem}_{counter}"
        candidate = trash_dir / name
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            counter += 1
            continue
        os.close(fd)
        return candidate


def move_to_trash(src: Path, trash_dir: Path) -> Path:
    """Переместить src в корзину (атомарно на той же ФС, иначе копированием)."""
    dst = trash_target(src, trash_dir)
    try:
        try:
            os.replace(src, dst)
        except OSError:
            shutil.move(str(src), str(dst))
    except BaseException:
        # перенос не удался — не оставляем пустую заготовку в корзине
        try:
            dst.unlink()
        except OSError:
            pass
        raise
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
