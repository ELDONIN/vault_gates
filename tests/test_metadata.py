import os
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from vault_gates import metadata

from tests.helpers import make_image, run_cmd, which


class TestMetadata(unittest.TestCase):
    def test_fs_guess_uses_earlier_mtime(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        p = tmp / "file.bin"
        p.write_bytes(b"x")
        ts = datetime(2010, 1, 1, 12, 0, 0).timestamp()
        os.utime(p, ns=(int(ts) * 1_000_000_000 + 123_000_000,) * 2)
        g = metadata.fs_guess(p)
        self.assertEqual(g.dt, datetime(2010, 1, 1, 12, 0, 0))
        self.assertEqual(g.ms, 123)
        self.assertIn(g.warnings[0], ("from_mtime", "from_birthtime"))

    @unittest.skipUnless(which("exiftool") and which("ffmpeg"), "нужны exiftool и ffmpeg")
    def test_exif_guess_priority(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        jpg = tmp / "a.jpg"
        make_image(jpg)
        run_cmd(["exiftool", "-overwrite_original",
                 "-DateTimeOriginal=2024:05:01 10:20:30",
                 "-SubSecTimeOriginal=123",
                 "-CreateDate=2030:01:01 00:00:00", str(jpg)])
        dt, ms = metadata.exif_guess(jpg)
        self.assertEqual(dt, datetime(2024, 5, 1, 10, 20, 30))
        self.assertEqual(ms, 123)

        jpg2 = tmp / "b.jpg"
        make_image(jpg2)
        run_cmd(["exiftool", "-overwrite_original",
                 "-CreateDate=2020:02:03 04:05:06", str(jpg2)])
        dt2, _ = metadata.exif_guess(jpg2)
        self.assertEqual(dt2, datetime(2020, 2, 3, 4, 5, 6))

        plain = tmp / "c.jpg"
        make_image(plain)
        self.assertIsNone(metadata.exif_guess(plain))


if __name__ == "__main__":
    unittest.main()
