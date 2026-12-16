import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from vault_gates import rename
from vault_gates.models import Options

from tests.helpers import make_image, make_log, run_cmd, which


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

    def test_dry_run_collisions_are_numbered(self):
        a = self.work / "IMG_20240102_030405.jpg"
        b = self.work / "2024-01-02_03.04.05.JPG"
        a.write_bytes(b"A")
        b.write_bytes(b"B")
        stats = self._run(Options(dry_run=True))
        self.assertEqual((stats.ok, stats.fail), (2, 0))
        log_text = (self.root / "logs" / "t.log").read_text(encoding="utf-8")
        self.assertIn("2024-01-02_03.04.05.jpeg", log_text)
        self.assertIn("2024-01-02_03.04.05_001.jpeg", log_text)
        self.assertTrue(a.exists())
        self.assertTrue(b.exists())

    def test_two_sources_same_target(self):
        a = self.work / "IMG_20240102_030405.jpg"
        b = self.work / "2024-01-02_03.04.05.JPG"
        a.write_bytes(b"A")
        b.write_bytes(b"B")
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (2, 0))
        first = self.work / "2024-01-02_03.04.05.jpeg"
        second = self.work / "2024-01-02_03.04.05_001.jpeg"
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.assertEqual({first.read_bytes(), second.read_bytes()}, {b"A", b"B"})

    def test_audio_gets_canonical_name(self):
        src = self.work / "photo_2024-01-02_03-04-05.mp3"
        src.write_bytes(b"x")
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue((self.work / "2024-01-02_03.04.05.mp3").exists())

    def test_mark_policy_never(self):
        p = self.work / "holiday.png"
        p.write_bytes(b"x")
        ts = datetime(2010, 1, 1, 12, 0, 0).timestamp()
        os.utime(p, ns=(int(ts) * 1_000_000_000,) * 2)
        stats = self._run(Options(mark_policy="never"))
        self.assertEqual(stats.ok, 1)
        self.assertTrue((self.work / "2010-01-01_12.00.00.png").exists())

    def test_collision_counter_past_999(self):
        base = "2024-01-02_03.04.05"
        (self.work / f"{base}.jpeg").write_bytes(b"0")
        for i in range(1, 1000):
            (self.work / f"{base}_{i:03d}.jpeg").write_bytes(b"x")
        src = self.work / "IMG_20240102_030405.jpg"
        src.write_bytes(b"new")
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        dst = self.work / f"{base}_1000.jpeg"
        self.assertTrue(dst.exists())
        self.assertEqual(dst.read_bytes(), b"new")

    def test_plan_one_returns_dataclass(self):
        src = self.work / "IMG_20240102_030405.jpg"
        src.write_bytes(b"x")
        plan = rename.plan_one(src, Options(), None, exiftool_ok=False)
        self.assertIsInstance(plan, rename.Plan)
        self.assertEqual((plan.action, plan.reason), ("rename", "date"))
        self.assertEqual(plan.ext, "jpeg")
        self.assertEqual(plan.source, "name")

    @unittest.skipUnless(sys.platform.startswith("linux") and which("stat"),
                         "нужен GNU stat (Linux)")
    def test_fs_birthtime_batched_single_stat_call(self):
        for i in range(3):
            p = self.work / f"img{i}.png"
            p.write_bytes(b"x")
            ts = datetime(2010, 1, 1, 12, 0, i).timestamp()
            os.utime(p, ns=(int(ts) * 1_000_000_000,) * 2)
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (3, 0))
        names = sorted(p.name for p in self.work.iterdir())
        for i in range(3):
            self.assertIn(f"2010-01-01_12.00.0{i}~.png", names)
        log_text = (self.root / "logs" / "t.log").read_text(encoding="utf-8")
        self.assertEqual(log_text.count("$ stat"), 1)

    def test_mark_position_prefix(self):
        p = self.work / "another.png"
        p.write_bytes(b"x")
        ts = datetime(2010, 1, 1, 12, 0, 0).timestamp()
        os.utime(p, ns=(int(ts) * 1_000_000_000,) * 2)
        stats = self._run(Options(mark_position="prefix"))
        self.assertEqual(stats.ok, 1)
        self.assertTrue((self.work / "~2010-01-01_12.00.00.png").exists())


@unittest.skipUnless(which("exiftool") and which("ffmpeg"), "нужны exiftool и ffmpeg")
class TestRenameExifBatch(unittest.TestCase):
    def test_exif_read_in_single_batch_call(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename"
            work.mkdir()
            cases = [
                ("a.jpg", "2024:05:01 10:20:30", "2024-05-01_10.20.30.jpeg"),
                ("b.jpg", "2024:05:02 10:20:30", "2024-05-02_10.20.30.jpeg"),
                ("c.jpg", "2024:05:03 10:20:30", "2024-05-03_10.20.30.jpeg"),
            ]
            for name, stamp, _expected in cases:
                jpg = work / name
                make_image(jpg)
                run_cmd(["exiftool", "-overwrite_original",
                         f"-DateTimeOriginal={stamp}", str(jpg)])

            log = make_log(root, "exifbatch")
            stats = rename.run(work, Options(), log)
            log.close()
            self.assertEqual((stats.ok, stats.fail), (3, 0))
            for _name, _stamp, expected in cases:
                self.assertTrue((work / expected).exists(), expected)
            log_text = (root / "logs" / "exifbatch.log").read_text(encoding="utf-8")
            self.assertEqual(log_text.count("$ exiftool"), 1)


if __name__ == "__main__":
    unittest.main()
