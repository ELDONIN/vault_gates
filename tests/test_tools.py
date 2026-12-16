import concurrent.futures as cf
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from vault_gates import context, tools
from vault_gates.errors import Interrupted
from vault_gates.tools import ToolResult

WORKER_SCRIPT = (
    "import sys, time\n"
    "path = sys.argv[1]\n"
    "with open(path, 'a') as fh:\n"
    "    fh.write('start\\n')\n"
    "    fh.flush()\n"
    "time.sleep(0.15)\n"
    "with open(path, 'a') as fh:\n"
    "    fh.write('end\\n')\n"
    "    fh.flush()\n"
)


class TestTools(unittest.TestCase):
    def setUp(self):
        self._prev = context.install(context.RunContext())
        self.addCleanup(context.install, self._prev)

    def test_tool_error_format(self):
        res = ToolResult(rc=3, stdout="out", stderr="line1\nline2\n", sec=0.1, cmd=["x"])
        msg = tools.tool_error("cjxl", res)
        self.assertIn("cjxl завершился с кодом 3", msg)
        self.assertIn("line2", msg)

    def test_tool_error_uses_stdout_when_no_stderr(self):
        res = ToolResult(rc=1, stdout="only stdout", stderr="", sec=0.1, cmd=["x"])
        msg = tools.tool_error("magick", res)
        self.assertIn("only stdout", msg)

    def test_run_tool_timeout(self):
        res = tools.run_tool([sys.executable, "-c", "import time; time.sleep(5)"],
                             timeout=0.2)
        self.assertEqual(res.rc, -9)

    def test_cancel_prevents_launch(self):
        context.current().cancel.set()
        with self.assertRaises(Interrupted):
            tools.run_tool([sys.executable, "-c", "print('never')"])

    def test_cancel_releases_waiter_for_slot(self):
        ctx = context.current()
        ctx.set_process_limit(1)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            marker = tmp / "started"
            holder_script = tmp / "holder.py"
            holder_script.write_text(
                "import sys, time\n"
                "open(sys.argv[1], 'w').write('go')\n"
                "time.sleep(1.0)\n", encoding="utf-8")
            results: dict[str, str] = {}

            def holder() -> None:
                try:
                    tools.run_tool([sys.executable, str(holder_script), str(marker)])
                    results["holder"] = "done"
                except Interrupted:
                    results["holder"] = "interrupted"

            t = threading.Thread(target=holder)
            t.start()
            deadline = time.time() + 5
            while not marker.exists() and time.time() < deadline:
                time.sleep(0.01)
            self.assertTrue(marker.exists(), "holder did not acquire the slot")

            def waiter() -> None:
                try:
                    tools.run_tool([sys.executable, "-c", "print('hi')"])
                    results["waiter"] = "done"
                except Interrupted:
                    results["waiter"] = "interrupted"

            w = threading.Thread(target=waiter)
            w.start()
            time.sleep(0.15)
            self.assertTrue(w.is_alive(), "waiter should be waiting for a slot")
            ctx.cancel.set()
            w.join(timeout=1.5)
            self.assertFalse(w.is_alive())
            self.assertEqual(results.get("waiter"), "interrupted")
            t.join(timeout=5)
            self.assertFalse(t.is_alive())

    def test_process_limit_serializes_tools(self):
        context.current().set_process_limit(1)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            script = tmp / "worker.py"
            script.write_text(WORKER_SCRIPT, encoding="utf-8")
            events = tmp / "events.txt"
            with cf.ThreadPoolExecutor(max_workers=2) as ex:
                futures = [ex.submit(tools.run_tool,
                                     [sys.executable, str(script), str(events)])
                           for _ in range(2)]
                for fut in futures:
                    self.assertEqual(fut.result().rc, 0)
            lines = events.read_text(encoding="utf-8").split()
            self.assertEqual(lines, ["start", "end", "start", "end"])


if __name__ == "__main__":
    unittest.main()
