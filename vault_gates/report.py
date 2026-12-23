"""Отчёты и человекочитаемые подписи: причины пропуска, размеры, сводные таблицы."""

from __future__ import annotations

from dataclasses import fields
from typing import Callable, Optional

from .models import Options, PipelineSummary, Stats
from .table import fit_table, render_table

# Коды причин пропуска/действий -> человекочитаемый текст
REASON_RU = {
    "prefix": "защищённый префикс",
    "canonical": "уже каноническое имя",
    "ext": "нормализация расширения",
    "no-date": "нет даты",
    "date": "дата в имени",
    "already-target": "уже целевой формат",
    "exists": "целевой файл уже существует",
    "target-busy": "цель занята другим заданием",
    "not-smaller": "результат не меньше исходника",
    "dry-run": "dry-run",
    "error": "ошибка",
    "apng": "APNG (анимация)",
    "audio-already-opus": "видео уже HEVC, аудио уже Opus",
    "already-marked": "маркер уже стоит",
    "no-mark": "маркера нет",
    "no-jpeg-reconstruction": "битстрим JPEG не восстанавливается (остаётся .jxl)",
}


def reason_text(code: str) -> str:
    """Человекочитаемое описание причины пропуска (неизвестный код — как есть)."""
    return REASON_RU.get(code, code)


def format_options(opts: Options) -> str:
    """Не-дефолтные опции запуска одной строкой (для шапки лога)."""
    defaults = Options()
    parts: list[str] = []
    for f in fields(defaults):
        value = getattr(opts, f.name, None)
        if value == getattr(defaults, f.name):
            continue
        parts.append(f"{f.name}={value}")
    return ", ".join(parts) if parts else "(все по умолчанию)"


_SIZE_UNITS = ((1_000_000_000, "ГБ"), (1_000_000, "МБ"), (1_000, "КБ"))


def format_size(nbytes: int) -> str:
    """Размер в десятичных КБ/МБ/ГБ (как в строке статистики «размер: … МБ»)."""
    for scale, unit in _SIZE_UNITS:
        if nbytes >= scale:
            return f"{nbytes / scale:.1f} {unit}"
    return f"{nbytes} Б"


def size_note(stats: Stats) -> str:
    """Строка «до → после (процент)» по счётчикам байт (или пустая строка)."""
    if not (stats.bytes_before and stats.bytes_after):
        return ""
    pct = 100.0 * stats.bytes_after / stats.bytes_before
    return (f"{stats.bytes_before / 1e6:.1f} МБ → "
            f"{stats.bytes_after / 1e6:.1f} МБ ({pct:.1f}%)")


def _short_label(label: str, folder: str) -> str:
    """Убрать из подписи этапа хвост «(папка)», если он дублирует заголовок пайплайна."""
    suffix = f" ({folder})"
    return label[:-len(suffix)] if folder and label.endswith(suffix) else label


# ---------------------------------------------------------------------------
# Сводные таблицы
# ---------------------------------------------------------------------------

def format_summary(rows: list[PipelineSummary], total_sec: float,
                   style: str = "plain",
                   max_width: Optional[int] = None,
                   title_painter: Optional[Callable[[str], str]] = None) -> list[str]:
    """Итоговая таблица: по строке на этап, выровненные колонки."""
    headers = ["пайплайн", "этап", "ok", "skip", "fail", "время"]
    aligns = ["l", "l", "r", "r", "r", "r"]
    body: list[list[str]] = []
    last_pipeline: Optional[str] = None
    for row in rows:
        if not row.stages:
            body.append([row.name, "—", str(row.stats.ok), str(row.stats.skip),
                         str(row.stats.fail), f"{row.sec:.1f} с"])
            last_pipeline = row.name
            continue
        for stage in row.stages:
            name = row.name if row.name != last_pipeline else ""
            body.append([name, _short_label(stage.label, row.folder.name),
                         str(stage.stats.ok), str(stage.stats.skip),
                         str(stage.stats.fail), f"{stage.sec:.1f} с"])
            last_pipeline = row.name
    title = f"Итого за запуск: {total_sec:.1f} с"
    if not body:
        return [title_painter(title) if title_painter else title]
    if style == "plain":
        return render_table(headers, body, aligns, style="plain",
                            title=title, title_painter=title_painter)
    if max_width is not None:
        headers, body, aligns = fit_table(headers, body, aligns, style, max_width,
                                          shrink_order=[1, 0])
    return render_table(headers, body, aligns, style=style, title=title,
                        title_painter=title_painter)


def format_stage_table(summary: PipelineSummary, style: str = "box",
                       max_width: Optional[int] = None,
                       title_painter: Optional[Callable[[str], str]] = None) -> list[str]:
    """Таблица этапов одного пайплайна (для печати по завершении пайплайна)."""
    headers = ["этап", "ok", "skip", "fail", "размер", "время"]
    aligns = ["l", "r", "r", "r", "l", "r"]
    folder = summary.folder.name
    body: list[list[str]] = [
        [_short_label(st.label, folder), str(st.stats.ok), str(st.stats.skip),
         str(st.stats.fail), size_note(st.stats) or "—", f"{st.sec:.1f} с"]
        for st in summary.stages
    ]
    if not body:
        body = [["—", str(summary.stats.ok), str(summary.stats.skip),
                 str(summary.stats.fail), size_note(summary.stats) or "—",
                 f"{summary.sec:.1f} с"]]
    title = summary.name
    if style == "plain":
        return render_table(headers, body, aligns, style="plain",
                            title_painter=title_painter)
    if max_width is not None:
        headers, body, aligns = fit_table(headers, body, aligns, style, max_width,
                                          shrink_order=[0], drop_order=[4])
    return render_table(headers, body, aligns, style=style, title=title,
                        title_painter=title_painter)
