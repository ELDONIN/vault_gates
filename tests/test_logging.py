import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vault_gates.logging_setup import Console, RunLog
from vault_gates.models import Stats


class TestLogging(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.log_dir = self.root / "logs"
        self.log_dir.mkdir()

    def _log(self, name="t", level="INFO", manifest=True,
             tool_output_full=False) -> RunLog:
        return RunLog(self.log_dir / f"{name}.log", Console(no_color=True),
                      manifest_path=(self.log_dir / f"{name}.jsonl") if manifest else None,
                      level=level, tool_output_full=tool_output_full)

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
        self.assertIn("размер: 1.0 МБ -> 0.5 МБ (50.0%)", buf.getvalue())
        text = (self.log_dir / "t.log").read_text(encoding="utf-8")
        self.assertIn("bytes: 1.0 МБ -> 0.5 МБ (50.0%)", text)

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


if __name__ == "__main__":
    unittest.main()
