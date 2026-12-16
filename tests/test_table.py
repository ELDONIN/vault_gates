import unittest

from vault_gates.table import (display_width, fit_table, pad, render_table,
                               table_width, truncate_middle)


class TestDisplayWidth(unittest.TestCase):
    def test_basic_wide_and_combining(self):
        self.assertEqual(display_width("abc"), 3)
        self.assertEqual(display_width("中文"), 4)
        self.assertEqual(display_width("e\u0301"), 1)
        self.assertEqual(display_width("中a"), 3)

    def test_pad_alignment(self):
        self.assertEqual(pad("abc", 5), "abc  ")
        self.assertEqual(pad("abc", 5, "r"), "  abc")
        self.assertEqual(pad("中", 4, "r"), "  中")

    def test_truncate_middle(self):
        self.assertEqual(truncate_middle("abcdefgh", 5), "ab…gh")
        self.assertEqual(truncate_middle("abc", 5), "abc")
        self.assertEqual(truncate_middle("中文中文", 5), "中…文")
        self.assertEqual(truncate_middle("abcdef", 1), "…")
        self.assertEqual(truncate_middle("abc", 0), "")


class TestRenderTable(unittest.TestCase):
    HEADERS = ["этап", "ok", "время"]
    ROWS = [["переименование", "12", "1.2 с"], ["JPEG XL", "1", "41.2 с"]]
    ALIGNS = ["l", "r", "r"]

    def _assert_equal_width(self, lines):
        widths = {display_width(line) for line in lines}
        self.assertEqual(len(widths), 1, lines)

    def test_box_style_has_frame_and_equal_width(self):
        lines = render_table(self.HEADERS, self.ROWS, self.ALIGNS, style="box",
                             title="rename")
        self.assertTrue(lines[0].startswith("╭"))
        self.assertIn("─ rename ", lines[0])
        self.assertTrue(lines[-1].startswith("╰"))
        self.assertTrue(lines[1].startswith("│") and lines[1].endswith("│"))
        self.assertTrue(lines[2].startswith("├"))
        self.assertTrue(lines[-2].startswith("│") and lines[-2].endswith("│"))
        self._assert_equal_width(lines)

    def test_ascii_style(self):
        lines = render_table(self.HEADERS, self.ROWS, self.ALIGNS, style="ascii")
        self.assertTrue(lines[0].startswith("+"))
        self.assertTrue(lines[1].startswith("|") and lines[1].endswith("|"))
        self.assertTrue(lines[2].startswith("+"))
        self._assert_equal_width(lines)

    def test_plain_style_has_no_borders(self):
        lines = render_table(self.HEADERS, self.ROWS, self.ALIGNS, style="plain",
                             title="Итого")
        text = "\n".join(lines)
        self.assertEqual(lines[0], "Итого")
        for ch in "╭│├╰+":
            self.assertNotIn(ch, text)
        self.assertIn("этап", lines[1])

    def test_light_style_has_rule_without_walls(self):
        lines = render_table(self.HEADERS, self.ROWS, self.ALIGNS, style="light")
        self.assertNotIn("│", "\n".join(lines))
        self.assertTrue(any("───" in line for line in lines))

    def test_footer_row_in_box(self):
        lines = render_table(self.HEADERS, self.ROWS, self.ALIGNS, style="box",
                             footer="исходники: удалено 3")
        self.assertIn("исходники: удалено 3", lines[-2])
        self._assert_equal_width(lines)

    def test_title_painter_colors_only_title(self):
        import re
        painter = lambda text: f"\033[1;35m{text}\033[0m"  # noqa: E731
        lines = render_table(self.HEADERS, self.ROWS, self.ALIGNS, style="box",
                             title="rename", title_painter=painter)
        self.assertIn("\033[1;35mrename\033[0m", lines[0])
        self.assertNotIn("\033", "".join(lines[1:]))
        stripped = [re.sub(r"\033\[[0-9;]*m", "", line) for line in lines]
        widths = {display_width(line) for line in stripped}
        self.assertEqual(len(widths), 1, stripped)

    def test_title_painter_in_plain_and_light(self):
        plain = render_table(self.HEADERS, self.ROWS, self.ALIGNS, style="plain",
                             title="Итого", title_painter=lambda s: f"<{s}>")
        self.assertEqual(plain[0], "<Итого>")
        self.assertNotIn("<", "\n".join(plain[1:]))
        light = render_table(self.HEADERS, self.ROWS, self.ALIGNS, style="light",
                             title="Итого", title_painter=lambda s: f"<{s}>")
        self.assertEqual(light[0], "<Итого>")
        self.assertNotIn("<", "\n".join(light[1:]))


class TestFitTable(unittest.TestCase):
    def test_shrinks_text_column_to_max_width(self):
        headers = ["этап", "ok"]
        rows = [["очень длинное название этапа", "12"]]
        h, r, _a = fit_table(headers, rows, ["l", "r"], "box", 24, shrink_order=[0])
        widths = [display_width(h[i]) for i in range(len(h))]
        for row in r:
            widths = [max(widths[i], display_width(row[i])) for i in range(len(h))]
        self.assertLessEqual(table_width(widths, "box"), 24)
        self.assertIn("…", r[0][0])
        self.assertEqual(r[0][1], "12")

    def test_drops_column_when_shrink_not_enough(self):
        headers = ["этап", "ok", "размер"]
        rows = [["этап", "1", "120.5 МБ → 30.1 МБ (25.0%)"]]
        h, r, a = fit_table(headers, rows, ["l", "r", "l"], "box", 22,
                            shrink_order=[0], drop_order=[2])
        self.assertEqual(h, ["этап", "ok"])
        self.assertEqual(r, [["этап", "1"]])
        self.assertEqual(len(a), 2)


if __name__ == "__main__":
    unittest.main()
