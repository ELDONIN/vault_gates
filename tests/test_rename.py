import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from vault_gates import rename
from vault_gates.models import Options

from tests.helpers import make_log


class TestRename(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.work = self.root / "rename"
        self.work.mkdir()

    def tearDown(self):
        self._td.cleanup()

    def _run(self, opts=None, name="t"):
        log = make_log(self.root, name)
        stats = rename.run(self.work, opts or Options(), log)
        log.close()
        return stats

    def test_rename_date_and_ext(self):
        src = self.work / "IMG_20240102_030405.JPG"
        src.write_bytes(b"hello")
        stats = self._run()
        self.assertEqual((stats.ok, stats.skip, stats.fail), (1, 0, 0))
        dst = self.work / "2024-01-02_03.04.05.jpeg"
        self.assertTrue(dst.exists())
        self.assertEqual(dst.read_bytes(), b"hello")
        self.assertFalse(src.exists())
        lines = (self.root / "logs" / "t.jsonl").read_text().splitlines()
        rec = json.loads(lines[0])
        self.assertEqual(rec["action"], "renamed")
        self.assertIn("from_name", rec["warnings"])
        self.assertNotIn("collision_counter", rec["warnings"])

    def test_canonical_ext_normalization_and_idempotency(self):
        src = self.work / "2024-01-02_03.04.05.JPG"
        src.write_bytes(b"x")
        stats = self._run()
        self.assertEqual(stats.ok, 1)
        self.assertTrue((self.work / "2024-01-02_03.04.05.jpeg").exists())
        stats2 = self._run(name="t2")
        self.assertEqual((stats2.ok, stats2.skip, stats2.fail), (0, 1, 0))

    def test_tif_to_tiff(self):
        src = self.work / "IMG_20240102_030405.TIF"
        src.write_bytes(b"x")
        self._run()
        self.assertTrue((self.work / "2024-01-02_03.04.05.tiff").exists())

    def test_collision_counter(self):
        existing = self.work / "2024-01-02_03.04.05.jpeg"
        existing.write_bytes(b"A")
        src = self.work / "IMG_20240102_030405.jpg"
        src.write_bytes(b"B")
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertEqual(existing.read_bytes(), b"A")
        moved = self.work / "2024-01-02_03.04.05_001.jpeg"
        self.assertTrue(moved.exists())
        self.assertEqual(moved.read_bytes(), b"B")
        recs = [json.loads(x) for x in
                (self.root / "logs" / "t.jsonl").read_text().splitlines()]
        renamed = [r for r in recs if r["action"] == "renamed"]
        self.assertIn("collision_counter", renamed[0]["warnings"])

    def test_skips(self):
        (self.work / "noext").write_bytes(b"x")
        (self.work / "notes.txt").write_text("text")
        (self.work / "ns_IMG_20240102_030405.jpg").write_bytes(b"p")
        ignore_dir = self.work / "ignore"
        ignore_dir.mkdir()
        (ignore_dir / "IMG_20240102_030405.jpg").write_bytes(b"i")
        sub_ignore = self.work / "sub" / "ignore"
        sub_ignore.mkdir(parents=True)
        (sub_ignore / "IMG_20240102_030405.jpg").write_bytes(b"i2")

        stats = self._run()
        self.assertEqual(stats.fail, 0)
        self.assertEqual(stats.ok, 0)
        self.assertTrue((self.work / "noext").exists())
        self.assertTrue((self.work / "notes.txt").exists())
        self.assertTrue((self.work / "ns_IMG_20240102_030405.jpg").exists())
        self.assertTrue((ignore_dir / "IMG_20240102_030405.jpg").exists())
        self.assertTrue((sub_ignore / "IMG_20240102_030405.jpg").exists())

    def test_mtime_marker(self):
        p = self.work / "holiday.png"
        p.write_bytes(b"x")
        ts = datetime(2010, 1, 1, 12, 0, 0).timestamp()
        os.utime(p, ns=(int(ts) * 1_000_000_000 + 123_000_000,) * 2)
        stats = self._run()
        self.assertEqual(stats.ok, 1)
        dst = self.work / "2010-01-01_12.00.00.123~.png"
        self.assertTrue(dst.exists(), sorted(x.name for x in self.work.iterdir()))

    def test_dry_run(self):
        src = self.work / "IMG_20240102_030405.jpg"
        src.write_bytes(b"x")
        stats = self._run(Options(dry_run=True))
        self.assertEqual(stats.ok, 1)
        self.assertTrue(src.exists())
        self.assertFalse((self.work / "2024-01-02_03.04.05.jpeg").exists())


if __name__ == "__main__":
    unittest.main()
