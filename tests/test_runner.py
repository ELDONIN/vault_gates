import concurrent.futures as cf
import sys
import tempfile
import unittest
from pathlib import Path

from vault_gates import context
from vault_gates.convert import runner
from vault_gates.models import Options

from tests.helpers import make_log


def _write_cmd(tmp: Path, size: int) -> list:
    return [sys.executable, "-c",
            "import sys; open(sys.argv[1], 'wb').write(b'x' * int(sys.argv[2]))",
            str(tmp), str(size)]


class TestConvertOne(unittest.TestCase):
    def setUp(self):
        self._prev_ctx = context.install(context.RunContext())
        self.addCleanup(context.install, self._prev_ctx)
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.work = self.root / "work"
        self.work.mkdir()
        self.log = make_log(self.root, "runner")
        self.addCleanup(self.log.close)

    def test_size_check_skips_when_not_smaller(self):
        src = self.work / "a.bin"
        src.write_bytes(b"1234567890")
        dst = self.work / "a.out"
        out = runner.convert_one(
            src, dst, lambda tmp: _write_cmd(tmp, 100), self.log,
            Options(), size_check=True)
        self.assertEqual((out.action, out.reason), ("skip", "not-smaller"))
        self.assertTrue(src.exists())
        self.assertFalse(dst.exists())

    def test_size_check_accepts_smaller_result(self):
        src = self.work / "a.bin"
        src.write_bytes(b"1234567890")
        dst = self.work / "a.out"
        out = runner.convert_one(
            src, dst, lambda tmp: _write_cmd(tmp, 2), self.log,
            Options(), size_check=True)
        self.assertEqual(out.action, "ok")
        self.assertEqual(out.disposed, "deleted")
        self.assertEqual(dst.read_bytes(), b"xx")
        self.assertFalse(src.exists())

    def test_trash_receives_source(self):
        src = self.work / "a.bin"
        src.write_bytes(b"1234567890")
        dst = self.work / "a.out"
        trash = self.root / "trash"
        out = runner.convert_one(
            src, dst, lambda tmp: _write_cmd(tmp, 2), self.log,
            Options(trash_dir=trash))
        self.assertEqual(out.action, "ok")
        self.assertEqual(out.disposed, "trashed")
        self.assertTrue(dst.exists())
        self.assertFalse(src.exists())
        self.assertEqual((trash / "a.bin").read_bytes(), b"1234567890")

    def test_skip_on_failure_returns_skip_with_reason(self):
        src = self.work / "a.jxl"
        src.write_bytes(b"data")
        dst = self.work / "a.jpeg"

        def build(tmp: Path) -> list:
            return [sys.executable, "-c",
                    "import sys; sys.stderr.write('no jpeg bitstream'); sys.exit(2)"]

        out = runner.convert_one(src, dst, build, self.log, Options(),
                                 skip_on_failure="no-jpeg-reconstruction")
        self.assertEqual((out.action, out.reason), ("skip", "no-jpeg-reconstruction"))
        self.assertEqual(out.error, "")
        self.assertTrue(src.exists())
        self.assertFalse(dst.exists())
        self.assertEqual(sorted(p.name for p in self.work.iterdir()), ["a.jxl"])

    def test_dry_run_does_not_count_bytes(self):
        src = self.work / "a.bin"
        src.write_bytes(b"1234567890")
        dst = self.work / "a.out"
        opts = Options(dry_run=True)
        out = runner.convert_one(src, dst, lambda tmp: _write_cmd(tmp, 2), self.log, opts)
        self.assertEqual((out.action, out.reason), ("ok", "dry-run"))
        self.assertEqual((out.src_size, out.dst_size), (0, 0))
        self.assertTrue(src.exists())
        self.assertFalse(dst.exists())

    def test_run_stage_dry_run_has_no_byte_stats(self):
        src = self.work / "a.bin"
        src.write_bytes(b"1234567890")
        dst = self.work / "a.out"
        opts = Options(dry_run=True)
        stats = runner.run_stage(
            [src],
            lambda item: runner.convert_one(item, dst, lambda tmp: _write_cmd(tmp, 2),
                                            self.log, opts),
            opts, self.log, jobs=1)
        self.assertEqual(stats.ok, 1)
        self.assertEqual((stats.bytes_before, stats.bytes_after), (0, 0))

    def test_failed_conversion_reports_error(self):
        src = self.work / "a.bin"
        src.write_bytes(b"data")
        dst = self.work / "a.out"

        def build(tmp: Path) -> list:
            return [sys.executable, "-c",
                    "import sys; sys.stderr.write('boom'); sys.exit(3)"]

        out = runner.convert_one(src, dst, build, self.log, Options())
        self.assertEqual((out.action, out.reason), ("fail", "error"))
        self.assertIn("boom", out.error)
        self.assertTrue(src.exists())
        self.assertFalse(dst.exists())

    def test_reservation_released_after_convert(self):
        src = self.work / "a.bin"
        src.write_bytes(b"data")
        dst = self.work / "a.out"
        out = runner.convert_one(src, dst, lambda tmp: _write_cmd(tmp, 2),
                                 self.log, Options())
        self.assertEqual(out.action, "ok")
        key = context.current().reserve_target(dst)
        self.assertIsNotNone(key)
        context.current().release_target(key)

    def test_parallel_same_target_is_reserved(self):
        src_a = self.work / "a.bin"
        src_b = self.work / "b.bin"
        src_a.write_bytes(b"aaaa")
        src_b.write_bytes(b"bbbb")
        dst = self.work / "out.bin"

        def build(tmp: Path) -> list:
            return [sys.executable, "-c",
                    "import sys, time; time.sleep(0.2); "
                    "open(sys.argv[1], 'wb').write(b'x' * 10)", str(tmp)]

        with cf.ThreadPoolExecutor(max_workers=2) as ex:
            futures = [
                ex.submit(runner.convert_one, s, dst, build, self.log, Options())
                for s in (src_a, src_b)
            ]
            outcomes = [f.result() for f in futures]
        actions = sorted(o.action for o in outcomes)
        self.assertEqual(actions, ["ok", "skip"])
        skipped = [o for o in outcomes if o.action == "skip"][0]
        self.assertIn(skipped.reason, ("target-busy", "exists"))
        self.assertTrue(dst.exists())
        leftovers = [p for p in (src_a, src_b) if p.exists()]
        self.assertEqual(len(leftovers), 1)


if __name__ == "__main__":
    unittest.main()
