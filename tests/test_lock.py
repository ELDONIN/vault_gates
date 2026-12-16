import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from vault_gates import layout, lock
from vault_gates.cli import cli_main

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestRunLock(unittest.TestCase):
    def test_acquire_and_release(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / layout.LOCK_FILE
            first = lock.RunLock(path)
            self.assertFalse(first.locked)
            self.assertTrue(first.acquire())
            self.assertTrue(first.locked)
            self.assertEqual(lock.read_pid(path), os.getpid())
            second = lock.RunLock(path)
            self.assertFalse(second.acquire())
            self.assertFalse(second.locked)
            first.release()
            self.assertFalse(first.locked)
            self.assertTrue(second.acquire())
            second.release()

    def test_read_pid_missing_or_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "x.lock"
            self.assertIsNone(lock.read_pid(path))
            path.write_text("not-a-pid\n", encoding="ascii")
            self.assertIsNone(lock.read_pid(path))


class TestCliLock(unittest.TestCase):
    def test_second_run_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            holder = lock.RunLock(root / layout.LOCK_FILE)
            self.assertTrue(holder.acquire())
            try:
                err = io.StringIO()
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    rc = cli_main(root, ["--dry-run", "--no-color", "rename"])
                self.assertEqual(rc, 2)
                self.assertIn("уже выполняется", err.getvalue())
                self.assertIn(str(os.getpid()), err.getvalue())
                # отклонённый запуск ничего не создаёт: ни логов, ни рабочих папок
                self.assertFalse((root / layout.FOLDER_LOGS).exists())
            finally:
                holder.release()
            with contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(root, ["--dry-run", "--no-color", "rename"])
            self.assertEqual(rc, 0)

    def test_lock_released_after_run(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(root, ["--dry-run", "--no-color", "rename"])
            self.assertEqual(rc, 0)
            probe = lock.RunLock(root / layout.LOCK_FILE)
            self.assertTrue(probe.acquire())
            probe.release()

    def test_lock_is_cross_process(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code = ("import sys\n"
                    "from pathlib import Path\n"
                    "from vault_gates.cli import cli_main\n"
                    "sys.exit(cli_main(Path.cwd(), sys.argv[1:]))\n")
            env = {**os.environ, "PYTHONPATH": str(PROJECT_ROOT)}
            cmd = [sys.executable, "-c", code, "--dry-run", "--no-color", "rename"]
            holder = lock.RunLock(root / layout.LOCK_FILE)
            self.assertTrue(holder.acquire())
            try:
                res = subprocess.run(cmd, cwd=root, env=env,
                                     capture_output=True, text=True)
                self.assertEqual(res.returncode, 2, res.stderr)
                self.assertIn("уже выполняется", res.stderr)
                self.assertIn(str(os.getpid()), res.stderr)
            finally:
                holder.release()
            res = subprocess.run(cmd, cwd=root, env=env,
                                 capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
