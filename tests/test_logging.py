import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vault_gates.logging_setup import (Console, RunLog, cleanup_legacy_logs,
                                       format_stage_table, format_summary, reason_text)
from vault_gates.models import Options, PipelineSummary, StageSummary, Stats


class TestLogging(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.log_dir = self.root / "logs"
        self.log_dir.mkdir()

    def _log(self, name="t", level="INFO", manifest=True,
             tool_output_full=False, verbose=False, log_format="text",
             table_style="plain", max_bytes=0) -> RunLog:
        return RunLog(self.log_dir / f"{name}.log",
                      Console(no_color=True, verbose=verbose, table_style=table_style),
                      manifest_path=(self.log_dir / f"{name}.jsonl") if manifest else None,
                      level=level, tool_output_full=tool_output_full,
                      max_bytes=max_bytes, log_format=log_format)

    def test_level_filtering(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            log = self._log(level="WARN")
            log.info("hidden info")
            log.warn("visible warn")
            log.close()
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertNotIn("hidden info", text)
        self.assertIn("visible warn", text)

    def test_debug_written_to_file(self):
        log = self._log(level="DEBUG")
        log.debug("dbg line")
        log.close()
        self.assertIn("dbg line", (self.log_dir / "t.log").read_text(encoding="utf-8"))

    def test_manifest_jsonl(self):
        log = self._log(manifest=True)
        log.manifest({"src": "a.jpg", "action": "renamed"})
        log.manifest({"src": "b.jpg", "action": "skipped"})
        log.close()
        lines = (self.log_dir / "t.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(x) for x in lines],
                         [{"src": "a.jpg", "action": "renamed"},
                          {"src": "b.jpg", "action": "skipped"}])

    def test_manifest_disabled(self):
        log = self._log(manifest=False)
        log.manifest({"src": "a.jpg"})
        log.close()
        self.assertFalse((self.log_dir / "t.jsonl").exists())

    def test_close_is_idempotent(self):
        log = self._log()
        log.file_info("x")
        log.close()
        log.close()

    def test_tool_records_are_not_interleaved(self):
        import threading
        from vault_gates.tools import ToolResult
        log = self._log()

        def emit(tag: str) -> None:
            for _ in range(15):
                log.tool(ToolResult(rc=0, stdout=tag * 3, stderr="", sec=0.0, cmd=[tag]))

        threads = [threading.Thread(target=emit, args=(tag,)) for tag in ("aaa", "bbb")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        log.close()
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        lines = [line for line in text.splitlines() if line.strip()]
        self.assertEqual(len(lines) % 3, 0)
        for start in range(0, len(lines), 3):
            head, stdout_line, body = lines[start:start + 3]
            match = re.search(r"\$ (\w+) ", head)
            self.assertIsNotNone(match, head)
            tag = match.group(1)
            self.assertIn("stdout:", stdout_line)
            self.assertEqual(body.strip(), tag * 3)

    def test_tool_output_truncated_for_success(self):
        from vault_gates.tools import ToolResult
        log = self._log()
        big = "x" * 5000
        log.tool(ToolResult(rc=0, stdout=big, stderr="", sec=0.1, cmd=["cjxl"]))
        log.close()
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn("обрезано", text)
        self.assertIn("5000 символов", text)
        self.assertNotIn(big, text)

    def test_tool_output_full_on_error(self):
        from vault_gates.tools import ToolResult
        log = self._log()
        big = "y" * 5000
        log.tool(ToolResult(rc=1, stdout="", stderr=big, sec=0.1, cmd=["ffmpeg"]))
        log.close()
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn(big, text)
        self.assertNotIn("обрезано", text)

    def test_tool_output_full_option_keeps_success_output(self):
        from vault_gates.tools import ToolResult
        log = self._log(tool_output_full=True)
        big = "z" * 5000
        log.tool(ToolResult(rc=0, stdout=big, stderr="", sec=0.1, cmd=["cjxl"]))
        log.close()
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn(big, text)
        self.assertNotIn("обрезано", text)

    def test_stat_reports_disposal(self):
        stats = Stats(ok=2, deleted=1, trashed=2)
        log = self._log()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            log.stat("X", stats)
        log.close()
        self.assertIn("исходники: удалено 1, в корзину 2", buf.getvalue())
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn("; исходники: удалено 1, в корзину 2", text)

    def test_stat_reports_size_note(self):
        stats = Stats(ok=1, bytes_before=1_000_000, bytes_after=500_000)
        log = self._log()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            log.stat("X", stats)
        log.close()
        self.assertIn("размер: 1.0 МБ → 0.5 МБ (50.0%)", buf.getvalue())
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn("bytes: 1.0 МБ → 0.5 МБ (50.0%)", text)

    def test_file_info_hidden_by_default(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            log = self._log()
            log.file_info("RENAMED 'a' -> 'b'")
            log.close()
        self.assertNotIn("RENAMED", buf.getvalue())
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn("[INFO] RENAMED 'a' -> 'b'", text)

    def test_file_info_shown_in_verbose(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            log = self._log(name="v", verbose=True)
            log.file_info("RENAMED 'a' -> 'b'")
            log.close()
        self.assertIn("RENAMED 'a' -> 'b'", buf.getvalue())

    def test_console_warn_error_prefixes_non_tty(self):
        console = Console(no_color=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            console.warn("first")
            console.error("line1\nline2")
        text = err.getvalue()
        self.assertIn("предупреждение: first", text)
        self.assertIn("ошибка: line1\n    │ line2", text)

    def test_console_stat_symbols_with_color(self):
        console = Console(no_color=True)
        console.use_color = True
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            console.stat(Stats(ok=2, skip=1), "Этап", 1.5)
        text = buf.getvalue()
        self.assertIn("\033[0;32m✓ 2", text)
        self.assertIn("1.5 с", text)
        self.assertNotIn("ok=", text)

    def test_console_stat_plain_when_no_color(self):
        console = Console(no_color=True)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            console.stat(Stats(ok=2, skip=1, fail=3), "Этап", 0.5)
        self.assertIn("ok=2 skip=1 fail=3", buf.getvalue())

    def test_quiet_suppresses_info_but_keeps_warnings(self):
        console = Console(no_color=True, quiet=True)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            console.info("info")
            console.stat(Stats(ok=1), "label")
            console.warn("warn")
            console.progress(1, 2, "f.jpg")
        self.assertEqual(out.getvalue(), "")
        self.assertIn("предупреждение: warn", err.getvalue())

    def test_tool_marker_and_multiline_indent(self):
        from vault_gates.tools import ToolResult
        log = self._log()
        log.tool(ToolResult(rc=0, stdout="line1\nline2", stderr="", sec=0.1,
                            cmd=["cjxl", "a.png", "a.jxl"]))
        log.close()
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn("[TOOL] $ cjxl a.png a.jxl (rc=0, 0.1s)", text)
        self.assertNotIn("[DEBUG]", text)
        lines = text.splitlines()
        self.assertTrue(any(line.endswith("] [TOOL] stdout:") for line in lines))
        self.assertIn("    line1", lines)
        self.assertIn("    line2", lines)
        # каждая запись начинается с "[", продолжения — с отступа
        self.assertTrue(all(line.startswith("[") or line.startswith("    ") for line in lines))

    def test_begin_pipeline_header(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            log = self._log()
            log.begin_pipeline("rename", self.root / "!03_rename", Options(dry_run=True),
                               encoding="переименование (кодирования нет)")
            log.close()
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn("vault_gates", text)
        self.assertIn("Пайплайн: rename", text)
        self.assertIn("Опции: dry_run=True", text)
        self.assertIn("Кодирование: переименование (кодирования нет)", text)
        # отдельного заголовка пайплайна в консоли нет — название есть в таблице
        self.assertEqual(buf.getvalue(), "")

    def test_jsonl_log_format(self):
        from vault_gates.tools import ToolResult
        with contextlib.redirect_stdout(io.StringIO()):
            log = self._log(name="j", manifest=False, log_format="jsonl")
            log.info("hello")
            log.stage("Этап")
            log.stat("Этап", Stats(ok=2, skip=1, bytes_before=10, bytes_after=5))
            log.tool(ToolResult(rc=0, stdout="out", stderr="", sec=0.2, cmd=["cjxl"]))
            log.close()
        records = [json.loads(line) for line in
                   (self.log_dir / "j.log").read_text(encoding="utf-8").splitlines()]
        kinds = {r["kind"] for r in records}
        for kind in ("log", "stage", "stat", "tool"):
            self.assertIn(kind, kinds)
        for rec in records:
            for key in ("ts", "level", "kind", "msg"):
                self.assertIn(key, rec)
        stat = next(r for r in records if r["kind"] == "stat")
        self.assertEqual((stat["ok"], stat["skip"], stat["bytes_before"]), (2, 1, 10))
        tool = next(r for r in records if r["kind"] == "tool" and "argv" in r)
        self.assertEqual(tool["argv"], ["cjxl"])
        self.assertEqual(tool["rc"], 0)

    def test_reason_text_maps_codes(self):
        self.assertEqual(reason_text("exists"), "целевой файл уже существует")
        self.assertEqual(reason_text("unknown-code"), "unknown-code")

    def test_format_summary_table(self):
        rows = [
            PipelineSummary("rename", Path("/x/!03_rename"),
                            Stats(ok=2, skip=1),
                            [StageSummary("Переименование (!03_rename)",
                                          Stats(ok=2, skip=1), 1.26)], 1.3),
            PipelineSummary("rename_jxl", Path("/x/!01_rename_jxl_opus_mkv"),
                            Stats(ok=1),
                            [StageSummary("JPEG XL (!01_rename_jxl_opus_mkv)",
                                          Stats(ok=1, bytes_before=1_000_000,
                                                bytes_after=500_000), 2.0)], 2.1),
            PipelineSummary("photos_to_PDF", Path("/x/!04_photos_to_PDF"), Stats(), [], 0.1),
        ]
        lines = format_summary(rows, 1.4)
        self.assertEqual(lines[0], "Итого за запуск: 1.4 с")
        joined = "\n".join(lines)
        self.assertIn("пайплайн", lines[1])
        self.assertIn("Переименование", joined)
        self.assertNotIn("(!03_rename)", joined)
        self.assertNotIn("размер", joined)  # размеры — в таблице этапов пайплайна
        self.assertIn("1.3 с", joined)
        self.assertIn("photos_to_PDF", joined)
        self.assertIn("2.0 с", joined)

    def test_format_summary_box_style(self):
        from vault_gates.table import display_width
        rows = [
            PipelineSummary("rename", Path("/x/!03_rename"), Stats(ok=2, skip=1),
                            [StageSummary("Переименование (!03_rename)",
                                          Stats(ok=2, skip=1), 1.26)], 1.3),
        ]
        lines = format_summary(rows, 1.3, style="box")
        text = "\n".join(lines)
        self.assertTrue(lines[0].startswith("╭"))
        self.assertTrue(lines[-1].startswith("╰"))
        self.assertIn("Итого за запуск: 1.3 с", lines[0])
        self.assertIn("Переименование", text)
        self.assertNotIn("(!03_rename)", text)  # хвост «(папка)» в этапе убран
        widths = {display_width(line) for line in lines}
        self.assertEqual(len(widths), 1, lines)

    def test_format_stage_table_box_style(self):
        from vault_gates.table import display_width
        stats = Stats(ok=1, bytes_before=1_000_000, bytes_after=500_000)
        summary = PipelineSummary(
            "rename_jxl", Path("/x/!01_rename_jxl_opus_mkv"), stats,
            [StageSummary("JPEG XL (!01_rename_jxl_opus_mkv)", stats, 2.0)], 2.1)
        lines = format_stage_table(summary, style="box")
        text = "\n".join(lines)
        self.assertTrue(lines[0].startswith("╭─ rename_jxl ─"))
        self.assertNotIn("!01_rename_jxl_opus_mkv", text)
        self.assertIn("этап", text)
        self.assertIn("размер", text)
        self.assertIn("JPEG XL", text)
        self.assertIn("1.0 МБ → 0.5 МБ (50.0%)", text)
        widths = {display_width(line) for line in lines}
        self.assertEqual(len(widths), 1, lines)

    def test_console_table_mode_suppresses_stat_lines(self):
        log = self._log(name="b", table_style="box")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            log.stage("Этап")
            log.stat("Этап (!03_rename)", Stats(ok=1))
            log.close()
        # в табличном режиме этапы видны в таблице, строки над ней не печатаются
        self.assertEqual(buf.getvalue(), "")

    def test_console_stage_is_silent_in_plain_mode(self):
        log = self._log(name="p", table_style="plain")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            log.stage("Этап")
            log.close()
        # заголовки этапов в консоль не печатаются и в plain-режиме
        self.assertEqual(buf.getvalue(), "")
        text = (self.log_dir / "p.log").read_text(encoding="utf-8")
        self.assertIn("=== Этап ===", text)

    def test_console_pipeline_table_prints_box_and_aggregates(self):
        console = Console(no_color=True, table_style="box")
        summary = PipelineSummary(
            "rename", Path("/x/!03_rename"), Stats(ok=2, deleted=1),
            [StageSummary("Переименование (!03_rename)",
                          Stats(ok=2, deleted=1), 0.5)], 0.6)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            console.pipeline_table(summary)
        out = buf.getvalue()
        self.assertTrue(out.startswith("\n╭─ rename ─"))  # пустая строка и только имя без папки
        self.assertIn("Переименование", out)
        self.assertIn("  исходники: удалено 1", out)

    def test_table_titles_colored_only_text(self):
        console = Console(no_color=True, table_style="box")
        console.use_color = True
        summary = PipelineSummary(
            "rename", Path("/x/!03_rename"), Stats(ok=1),
            [StageSummary("Переименование (!03_rename)", Stats(ok=1), 0.1)], 0.2)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            console.pipeline_table(summary)
            console.summary([summary], 0.2)
        out = buf.getvalue()
        self.assertIn("╭─ \033[1;35mrename\033[0m ─", out)
        self.assertIn("╭─ \033[1;35mИтого за запуск: 0.2 с\033[0m ─", out)
        self.assertNotIn("\033[1;36", out)
        for line in out.splitlines():
            if line.startswith(("│", "├", "╰")):
                self.assertNotIn("\033", line)

    def test_summary_title_colored_only_text_in_plain(self):
        console = Console(no_color=True, table_style="plain")
        console.use_color = True
        summary = PipelineSummary(
            "rename", Path("/x/!03_rename"), Stats(ok=1),
            [StageSummary("Переименование (!03_rename)", Stats(ok=1), 0.1)], 0.2)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            console.summary([summary], 0.2)
        lines = buf.getvalue().splitlines()
        self.assertEqual(lines[0], "")  # пустая строка перед таблицей
        self.assertEqual(lines[1], "\033[1;35mИтого за запуск: 0.2 с\033[0m")
        self.assertNotIn("\033", "\n".join(lines[2:]))

    def test_format_tables_title_painter(self):
        summary = PipelineSummary(
            "rename", Path("/x/!03_rename"), Stats(ok=1),
            [StageSummary("Переименование (!03_rename)", Stats(ok=1), 0.1)], 0.2)
        lines = format_stage_table(summary, style="box",
                                   title_painter=lambda s: f"<{s}>")
        self.assertTrue(lines[0].startswith("╭─ <rename> ─"))
        self.assertNotIn("<", "\n".join(lines[1:]))
        lines2 = format_summary([summary], 0.2, title_painter=lambda s: f"<{s}>")
        self.assertEqual(lines2[0], "<Итого за запуск: 0.2 с>")
        self.assertNotIn("<", "\n".join(lines2[1:]))

    def test_table_style_auto_resolution(self):
        class FakeTTY:
            encoding = "utf-8"

            def isatty(self):
                return True

            def write(self, text):
                return len(text)

            def flush(self):
                pass

        with mock.patch.object(sys, "stdout", FakeTTY()):
            console = Console(no_color=True)
            self.assertEqual(console.style, "box")
            self.assertTrue(console.table_mode)

        class FakeCpTty(FakeTTY):
            encoding = "cp1251"

        with mock.patch.object(sys, "stdout", FakeCpTty()):
            self.assertEqual(Console(no_color=True).style, "ascii")
        with mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(Console(no_color=True).style, "plain")
        self.assertEqual(Console(no_color=True, table_style="light").style, "light")

    def test_warn_clears_progress_line(self):
        class FakeTTY:
            def __init__(self) -> None:
                self.data: list[str] = []

            def write(self, text: str) -> int:
                self.data.append(text)
                return len(text)

            def flush(self) -> None:
                pass

            def isatty(self) -> bool:
                return True

        fake = FakeTTY()
        console = Console(no_color=True)
        with mock.patch.object(sys, "stdout", fake), \
                contextlib.redirect_stderr(io.StringIO()):
            console.progress(1, 2, "file.jpg")
            console.warn("problem")
        joined = "".join(fake.data)
        self.assertEqual(joined.count("\r\033[2K"), 2, repr(joined))


class TestLogTruncation(unittest.TestCase):
    PREFIXES = ["rename"]

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.log_dir = Path(self._td.name) / "logs"
        self.log_dir.mkdir()

    def _log(self, name="t", max_bytes=0, log_format="text",
             manifest=False) -> RunLog:
        return RunLog(
            self.log_dir / f"{name}.log", Console(no_color=True),
            manifest_path=(self.log_dir / f"{name}.jsonl") if manifest else None,
            max_bytes=max_bytes, log_format=log_format)

    def test_log_truncated_keeps_newest_records(self):
        log = self._log(max_bytes=2000)
        for i in range(40):
            log.info(f"строка-{i:02d} " + "x" * 60)
        log.close()
        path = self.log_dir / "t.log"
        text = path.read_text(encoding="utf-8")
        self.assertIn("строка-39", text)
        self.assertNotIn("строка-00", text)
        self.assertIn("лог обрезан по лимиту", text)
        self.assertLessEqual(path.stat().st_size, 2000)
        lines = text.splitlines()
        self.assertTrue(all(line.startswith("[") or line.startswith("    ")
                            for line in lines))

    def test_multiline_record_not_cut_in_half(self):
        log = self._log(max_bytes=800)
        for i in range(20):
            log.info(f"запись-{i:02d}\nстрока A {i}\nстрока B {i}")
        log.close()
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertTrue(lines)
        self.assertTrue(lines[0].startswith("["), lines[0])
        self.assertTrue(all(line.startswith("[") or line.startswith("    ")
                            for line in lines))
        self.assertIn("строка B 19", text)

    def test_no_truncation_without_limit(self):
        log = self._log(max_bytes=0)
        for i in range(40):
            log.info(f"строка-{i:02d} " + "x" * 60)
        log.close()
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn("строка-00", text)
        self.assertIn("строка-39", text)
        self.assertNotIn("лог обрезан", text)

    def test_jsonl_log_truncation_keeps_valid_records(self):
        log = self._log(name="j", max_bytes=2000, log_format="jsonl")
        for i in range(40):
            log.info(f"rec-{i:02d} " + "y" * 60)
        log.close()
        text = (self.log_dir / "j.log").read_text(encoding="utf-8")
        records = [json.loads(line) for line in text.splitlines()]
        msgs = [r["msg"] for r in records]
        self.assertTrue(any("rec-39" in m for m in msgs))
        self.assertFalse(any("rec-00" in m for m in msgs))
        self.assertTrue(any("лог обрезан по лимиту" in m for m in msgs))

    def test_manifest_truncated_without_marker(self):
        log = self._log(name="m", max_bytes=2000, manifest=True)
        for i in range(30):
            log.manifest({"src": f"src-{i:02d}", "action": "renamed",
                          "pad": "z" * 40})
        log.close()
        text = (self.log_dir / "m.jsonl").read_text(encoding="utf-8")
        records = [json.loads(line) for line in text.splitlines()]
        srcs = [r["src"] for r in records]
        self.assertIn("src-29", srcs)
        self.assertNotIn("src-00", srcs)
        # маркер в манифест не пишется: все строки — записи схемы {src, action}
        self.assertTrue(all("action" in r for r in records))

    def test_oversized_record_is_written_then_trimmed(self):
        log = self._log(max_bytes=200)
        log.info("A" * 500)
        log.close()
        self.assertIn("A" * 500, (self.log_dir / "t.log").read_text(encoding="utf-8"))
        log = self._log(max_bytes=200)
        log.info("tail-visible")
        log.close()
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn("tail-visible", text)
        self.assertNotIn("A" * 500, text)

    def test_runs_append_to_fixed_file(self):
        for marker in ("первый", "второй"):
            log = self._log()
            log.info(marker)
            log.close()
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn("первый", text)
        self.assertIn("второй", text)

    def test_cleanup_legacy_logs(self):
        legacy_log = self.log_dir / "rename_20240101_000000.log"
        legacy_manifest = self.log_dir / "rename_20240101_000000_2.jsonl"
        foreign = self.log_dir / "notes.log"
        other = self.log_dir / "rename_20240101_000000.txt"
        for path in (legacy_log, legacy_manifest, foreign, other):
            path.write_text("x", encoding="utf-8")
        removed = cleanup_legacy_logs(self.log_dir, self.PREFIXES)
        self.assertEqual(sorted(p.name for p in removed),
                         [legacy_log.name, legacy_manifest.name])
        self.assertFalse(legacy_log.exists())
        self.assertFalse(legacy_manifest.exists())
        self.assertTrue(foreign.exists())
        self.assertTrue(other.exists())


if __name__ == "__main__":
    unittest.main()
