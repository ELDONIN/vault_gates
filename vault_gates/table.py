"""Отрисовка таблиц в консоли: ширина с учётом Unicode, стили рамок.

Стили:
  box   — рамки из символов Unicode (╭─┬─╮ │ ├─┼─┤ ╰─┴─╯);
  light — без боковых рамок, только линия под заголовком;
  ascii — рамки из + - | (для не-UTF-8 терминалов);
  plain — выровненные колонки без рамок (для пайпов и логов).
"""

from __future__ import annotations

import unicodedata
from typing import Callable, Optional, Sequence

_BOX = {"h": "─", "v": "│", "tl": "╭", "tm": "┬", "tr": "╮",
        "ml": "├", "mm": "┼", "mr": "┤", "bl": "╰", "bm": "┴", "br": "╯"}
_ASCII = {"h": "-", "v": "|", "tl": "+", "tm": "+", "tr": "+",
          "ml": "+", "mm": "+", "mr": "+", "bl": "+", "bm": "+", "br": "+"}


def display_width(text: str) -> int:
    """Ширина строки в колонках терминала (широкие символы — 2, диакритика — 0)."""
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def pad(text: str, width: int, align: str = "l") -> str:
    """Дополнить строку пробелами до ширины width (l/r/c)."""
    gap = max(0, width - display_width(text))
    if align == "r":
        return " " * gap + text
    if align == "c":
        left = gap // 2
        return " " * left + text + " " * (gap - left)
    return text + " " * gap


def _take_prefix(text: str, width: int) -> str:
    out: list[str] = []
    used = 0
    for ch in text:
        w = display_width(ch)
        if used + w > width:
            break
        out.append(ch)
        used += w
    return "".join(out)


def _take_suffix(text: str, width: int) -> str:
    out: list[str] = []
    used = 0
    for ch in reversed(text):
        w = display_width(ch)
        if used + w > width:
            break
        out.append(ch)
        used += w
    return "".join(reversed(out))


def truncate_middle(text: str, width: int) -> str:
    """Обрезать строку по середине до width колонок с многоточием."""
    if width <= 0:
        return ""
    if display_width(text) <= width:
        return text
    if width == 1:
        return "…"
    target = width - 1
    head_target = (target + 1) // 2
    tail_target = target - head_target
    return _take_prefix(text, head_target) + "…" + _take_suffix(text, tail_target)


def table_width(widths: Sequence[int], style: str) -> int:
    """Полная ширина таблицы по ширинам колонок для выбранного стиля."""
    n = len(widths)
    if n == 0:
        return 0
    if style in ("box", "ascii"):
        return sum(widths) + 3 * n + 1
    return sum(widths) + 2 * (n - 1)


def fit_table(headers: list[str], rows: list[list[str]], aligns: list[str],
              style: str, max_width: int, shrink_order: Sequence[int] = (),
              drop_order: Sequence[int] = (), min_width: int = 4
              ) -> tuple[list[str], list[list[str]], list[str]]:
    """Ужать таблицу под max_width: обрезка текстовых колонок, затем удаление колонок.

    shrink_order — индексы колонок в порядке, в котором их можно обрезать;
    drop_order — индексы колонок, которые можно убрать целиком, если обрезки мало.
    """
    headers = list(headers)
    rows = [list(r) for r in rows]
    aligns = list(aligns)
    shrink_order = [c for c in shrink_order if 0 <= c < len(headers)]
    drop_order = [c for c in drop_order if 0 <= c < len(headers)]

    def col_widths() -> list[int]:
        return [max([display_width(headers[i]),
                     *(display_width(r[i]) for r in rows)])
                for i in range(len(headers))]

    def drop_col(idx: int) -> None:
        nonlocal shrink_order, drop_order
        del headers[idx]
        for r in rows:
            del r[idx]
        del aligns[idx]
        shrink_order = [c - 1 if c > idx else c for c in shrink_order if c != idx]
        drop_order = [c - 1 if c > idx else c for c in drop_order if c != idx]

    def truncate_col(idx: int, width: int) -> None:
        headers[idx] = truncate_middle(headers[idx], width)
        for r in rows:
            r[idx] = truncate_middle(r[idx], width)

    while headers:
        widths = col_widths()
        excess = table_width(widths, style) - max_width
        if excess <= 0:
            break
        for idx in shrink_order:
            cur = widths[idx]
            if cur <= min_width:
                continue
            truncate_col(idx, max(min_width, cur - excess))
            break
        else:
            if drop_order:
                drop_col(drop_order[0])
                continue
            break
    return headers, rows, aligns


def render_table(headers: Sequence[str], rows: Sequence[Sequence[str]],
                 aligns: Sequence[str] | None = None, style: str = "box",
                 title: str | None = None, footer: str | None = None,
                 title_painter: Optional[Callable[[str], str]] = None) -> list[str]:
    """Отрисовать таблицу в заданном стиле; возвращает готовые строки.

    title_painter применяется только к тексту заголовка (рамки и отступы не красятся;
    ширина строк считается по «сырому» тексту, ANSI-коды её не ломают).
    """
    headers = [str(h) for h in headers]
    body = [[str(c) for c in r] for r in rows]
    n = len(headers)
    if n == 0:
        return [title_painter(title) if (title and title_painter) else title] if title else []
    aligns = list(aligns) if aligns else ["l"] * n
    widths = [max([display_width(headers[i]),
                   *(display_width(r[i]) for r in body)])
              for i in range(n)]

    def cells_line(cells: Sequence[str]) -> list[str]:
        return [pad(cell, widths[i], aligns[i]) for i, cell in enumerate(cells)]

    shown_title = title_painter(title) if (title and title_painter) else title

    if style == "plain":
        lines: list[str] = [shown_title] if shown_title else []
        lines.append("  " + "  ".join(cells_line(headers)).rstrip())
        lines.extend("  " + "  ".join(cells_line(r)).rstrip() for r in body)
        if footer:
            lines.append(footer)
        return lines

    if style == "light":
        lines = [shown_title] if shown_title else []
        lines.append("  " + "  ".join(cells_line(headers)).rstrip())
        inner_w = sum(widths) + 2 * (n - 1)
        lines.append("  " + "─" * inner_w)
        lines.extend("  " + "  ".join(cells_line(r)).rstrip() for r in body)
        if footer:
            lines.append("  " + "─" * inner_w)
            lines.append(footer)
        return lines

    chars = _BOX if style == "box" else _ASCII
    inner = sum(widths) + 3 * n - 1  # ширина между внешними вертикалями

    def rule(left: str, mid: str, right: str) -> str:
        return (chars[left] + chars[mid].join(chars["h"] * (w + 2) for w in widths)
                + chars[right])

    lines = []
    if title:
        text = truncate_middle(title, max(1, inner - 3))
        shown = title_painter(text) if title_painter else text
        lines.append(chars["tl"] + chars["h"] + f" {shown} "
                     + chars["h"] * (inner - display_width(text) - 3) + chars["tr"])
    else:
        lines.append(rule("tl", "tm", "tr"))
    lines.append(chars["v"]
                 + chars["v"].join(" " + c + " " for c in cells_line(headers))
                 + chars["v"])
    lines.append(rule("ml", "mm", "mr"))
    for r in body:
        lines.append(chars["v"]
                     + chars["v"].join(" " + c + " " for c in cells_line(r))
                     + chars["v"])
    if footer:
        lines.append(rule("ml", "mm", "mr"))
        text = truncate_middle(footer, max(1, inner - 2))
        lines.append(chars["v"] + " " + pad(text, inner - 2) + " " + chars["v"])
    lines.append(rule("bl", "bm", "br"))
    return lines
