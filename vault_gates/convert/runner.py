"""Общий раннер этапов конвертации."""

from __future__ import annotations

import concurrent.futures as cf
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .. import fsutil, tools
from ..errors import ConversionError, Interrupted
from ..models import Options, Stats


@dataclass
class Outcome:
    src: Path
    dst: Optional[Path]
    action: str  # ok | skip | fail
    reason: str = ""
    src_size: int = 0
    dst_size: int = 0


def size_of(path: Optional[Path]) -> int:
    if path is None:
        return 0
    try:
        return path.stat().st_size
    except OSError:
        return 0


def skip_outcome(src: Path, dst: Path, reason: str) -> Outcome:
    return Outcome(src, dst, "skip", reason, size_of(src), size_of(dst))


def convert_one(src: Path, dst: Path, build_cmd: Callable[[Path], list], log,
                opts: Options, *, size_check: bool = False,
                preserve_mtime: bool = False) -> Outcome:
    """Конвертировать один файл: temp + проверка + атомарный os.replace."""
    src_size = size_of(src)
    if dst == src:
        return skip_outcome(src, dst, "already-target")
    if dst.exists() and not opts.overwrite:
        return skip_outcome(src, dst, "exists")
    if opts.dry_run:
        log.info(f"[dry-run] '{src.name}' -> '{dst.name}'")
        return Outcome(src, dst, "ok", "dry-run", src_size, 0)

    tmp = fsutil.temp_path_for(dst)
    try:
        cmd = build_cmd(tmp)
        res = tools.run_tool(cmd, log=log)
        ok = res.rc == 0 and tmp.exists() and tmp.stat().st_size > 0
        if not ok:
            tail = tools.tail(res.stderr) or tools.tail(res.stdout)
            exe = Path(res.cmd[0]).name
            msg = f"{exe} завершился с кодом {res.rc}"
            if tail:
                msg += f":\n{tail}"
            raise ConversionError(msg)
        new_size = tmp.stat().st_size
        if size_check and new_size >= src_size:
            tmp.unlink(missing_ok=True)
            return Outcome(src, dst, "skip", "not-smaller", src_size, new_size)
        if preserve_mtime:
            st = src.stat()
            os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(tmp, dst)
        if dst != src and not opts.keep_source:
            try:
                src.unlink()
            except OSError as exc:
                log.warn(f"Не удалось удалить исходник '{src}': {exc}")
        return Outcome(src, dst, "ok", "", src_size, new_size)
    except Interrupted:
        tmp.unlink(missing_ok=True)
        raise
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        return Outcome(src, dst, "fail", str(exc), src_size, 0)


def run_stage(files: list[Path], worker: Callable[[Path], Outcome],
              opts: Options, log, jobs: Optional[int] = None) -> Stats:
    """Запустить worker по файлам (пул потоков) и агрегировать статистику."""
    stats = Stats()
    if not files:
        log.file_info("Файлы для обработки не найдены.")
        return stats
    workers = opts.effective_jobs() if jobs is None else jobs
    total = len(files)
    done = 0
    lock = threading.Lock()
    results: list[Outcome] = []

    def wrapped(src: Path) -> Outcome:
        nonlocal done
        if tools.CANCEL.is_set():
            raise Interrupted()
        out = worker(src)
        with lock:
            done += 1
            log.progress(done, total, src.name)
        return out

    try:
        if workers <= 1:
            for src in files:
                results.append(wrapped(src))
        else:
            ex = cf.ThreadPoolExecutor(max_workers=workers)
            futs = {ex.submit(wrapped, src): src for src in files}
            try:
                for fut in cf.as_completed(futs):
                    try:
                        results.append(fut.result())
                    except Interrupted:
                        raise
                    except Exception as exc:  # неожиданная ошибка в worker
                        src = futs[fut]
                        results.append(Outcome(src, None, "fail", str(exc), size_of(src), 0))
            except BaseException:
                tools.CANCEL.set()
                for fut in futs:
                    fut.cancel()
                ex.shutdown(wait=True, cancel_futures=True)
                raise
            else:
                ex.shutdown(wait=True)
    finally:
        log.progress_done()

    for out in results:
        if out.action == "ok":
            stats.ok += 1
            stats.bytes_before += out.src_size
            stats.bytes_after += out.dst_size
            if out.reason != "dry-run":
                log.file_info(f"OK: '{out.src}' -> '{out.dst}' ({out.src_size} -> {out.dst_size})")
        elif out.action == "skip":
            stats.skip += 1
            log.file_info(f"Пропуск: '{out.src}' ({out.reason})")
        else:
            stats.fail += 1
            log.error(f"Ошибка '{out.src}': {out.reason}")
    return stats
