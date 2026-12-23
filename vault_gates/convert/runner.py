"""Общий раннер этапов конвертации."""

from __future__ import annotations

import concurrent.futures as cf
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .. import context, fsutil, tools
from ..errors import ConversionError, Interrupted
from ..report import format_size, reason_text
from ..models import Options, Stats
from ..runlog import LogSink


@dataclass
class Outcome:
    src: Path
    dst: Optional[Path]
    action: str  # ok | skip | fail
    reason: str = ""
    src_size: int = 0
    dst_size: int = 0
    error: str = ""
    disposed: str = ""  # "" | "deleted" | "trashed"


def size_of(path: Optional[Path]) -> int:
    if path is None:
        return 0
    try:
        return path.stat().st_size
    except OSError:
        return 0


def skip_outcome(src: Path, dst: Path, reason: str) -> Outcome:
    return Outcome(src, dst, "skip", reason, size_of(src), size_of(dst))


def convert_one(src: Path, dst: Path, build_cmd: Callable[[Path], list],
                log: LogSink, opts: Options, *, size_check: bool = False,
                preserve_mtime: bool = False,
                allow_inplace: bool = False,
                skip_on_failure: str = "") -> Outcome:
    """Конвертировать один файл: temp + проверка + атомарный os.replace.

    Целевое имя резервируется на время конвертации, чтобы два параллельных
    потока с разными исходниками и одинаковым stem (a.jpg + a.png → a.jxl)
    не перезаписали результат друг друга.

    skip_on_failure — код причины, если ненулевой код возврата утилиты и/или
    пустой результат считаются штатным пропуском, а не ошибкой (например,
    `djxl -J` для `.jxl` без восстановимого JPEG-битстрима).
    """
    src_size = size_of(src)
    if dst == src and not allow_inplace:
        return skip_outcome(src, dst, "already-target")
    if dst != src and dst.exists() and not opts.overwrite:
        return skip_outcome(src, dst, "exists")
    if opts.dry_run:
        log.info(f"PLAN '{src.name}' -> '{dst.name}' (dry-run)")
        # dry-run ничего не кодирует: байты не должны попадать в статистику
        return Outcome(src, dst, "ok", "dry-run", 0, 0)

    ctx = context.current()
    key = ctx.reserve_target(dst)
    if key is None:
        return skip_outcome(src, dst, "target-busy")
    tmp = fsutil.temp_path_for(dst)
    try:
        # повторная проверка после резервирования: цель могла появиться,
        # пока мы ждали освобождения/захвата
        if dst != src and dst.exists() and not opts.overwrite:
            return skip_outcome(src, dst, "exists")
        cmd = build_cmd(tmp)
        res = tools.run_tool(cmd, log=log)
        ok = res.rc == 0 and tmp.exists() and tmp.stat().st_size > 0
        if not ok:
            if skip_on_failure:
                tmp.unlink(missing_ok=True)
                return Outcome(src, dst, "skip", skip_on_failure, src_size, 0)
            raise ConversionError(tools.tool_error(Path(res.cmd[0]).name, res))
        new_size = tmp.stat().st_size
        if size_check and new_size >= src_size:
            tmp.unlink(missing_ok=True)
            return Outcome(src, dst, "skip", "not-smaller", src_size, new_size)
        if preserve_mtime:
            st = src.stat()
            os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(tmp, dst)
        disposed = ""
        if dst != src and not opts.keep_source:
            try:
                trashed = fsutil.remove_or_trash(src, opts.trash_dir)
                if trashed is not None:
                    disposed = "trashed"
                    log.file_info(f"TRASHED '{src}' -> '{trashed}'")
                else:
                    disposed = "deleted"
            except OSError as exc:
                log.warn(f"Не удалось удалить исходник '{src}': {exc}")
        return Outcome(src, dst, "ok", "", src_size, new_size, "", disposed)
    except Interrupted:
        tmp.unlink(missing_ok=True)
        raise
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        return Outcome(src, dst, "fail", "error", src_size, 0, str(exc))
    finally:
        ctx.release_target(key)


def run_stage(files: list[Path], worker: Callable[[Path], Outcome],
              opts: Options, log: LogSink, jobs: Optional[int] = None) -> Stats:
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
    ctx = context.current()

    def wrapped(src: Path) -> Outcome:
        nonlocal done
        if ctx.cancelled:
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
                        results.append(Outcome(src, None, "fail", "error",
                                               size_of(src), 0, str(exc)))
            except BaseException:
                ctx.request_cancel()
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
            if out.disposed == "deleted":
                stats.deleted += 1
            elif out.disposed == "trashed":
                stats.trashed += 1
            if out.reason != "dry-run":
                sizes = f"{format_size(out.src_size)} -> {format_size(out.dst_size)}"
                if out.src == out.dst:
                    log.file_info(f"CONVERTED '{out.dst}' ({sizes})")
                else:
                    log.file_info(f"CONVERTED '{out.src}' -> '{out.dst}' ({sizes})")
        elif out.action == "skip":
            stats.skip += 1
            log.file_info(f"SKIPPED '{out.src}' ({reason_text(out.reason)})")
        else:
            stats.fail += 1
            log.error(f"FAILED '{out.src}': {out.error or reason_text(out.reason)}")
    return stats
