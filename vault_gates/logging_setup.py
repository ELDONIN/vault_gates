"""Совместимый фасад логирования.

Реализация разделена на модули:
  - `console.py` — вывод в консоль (`Console`);
  - `report.py`  — подписи, размеры и сводные таблицы;
  - `runlog.py`  — лог-файл пайплайна и манифест (`RunLog`, `cleanup_legacy_logs`).
Модуль оставлен для прежних импортов вида
`from vault_gates.logging_setup import Console, RunLog`.
"""

from __future__ import annotations

from .console import Console
from .report import (REASON_RU, format_options, format_size, format_stage_table,
                     format_summary, reason_text, size_note)
from .runlog import (LEVELS, TOOL_OUTPUT_LIMIT, LogSink, RunLog,
                     cleanup_legacy_logs, truncate_tool_output)

__all__ = [
    "Console",
    "LEVELS",
    "LogSink",
    "REASON_RU",
    "RunLog",
    "TOOL_OUTPUT_LIMIT",
    "cleanup_legacy_logs",
    "format_options",
    "format_size",
    "format_stage_table",
    "format_summary",
    "reason_text",
    "size_note",
    "truncate_tool_output",
]
