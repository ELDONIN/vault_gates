import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from vault_gates import context, metadata, tools
from vault_gates.errors import Interrupted

from tests.helpers import make_image, make_log, run_cmd, which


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

    @unittest.skipUnless(sys.platform.startswith("linux") and which("stat"),
                         "нужен GNU stat (Linux)")
    def test_birthtime_batch_matches_per_file(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        p1 = tmp / "a.bin"
        p2 = tmp / "b.bin"
        p1.write_bytes(b"1")
        p2.write_bytes(b"2")
        batch = metadata.birthtime_batch([p1, p2])
        self.assertIsNotNone(batch)
        for path in (p1, p2):
            expected = metadata._birthtime_linux(path)
            if expected[0] is None:
                self.assertNotIn(str(path), batch)
            else:
                self.assertEqual(batch.get(str(path)), expected)

    def test_exif_present_batch_continues_after_failed_batch(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        p1 = tmp / "a.jpg"
        p2 = tmp / "b.jpg"
        p1.write_bytes(b"x")
        p2.write_bytes(b"y")
        payload = json.dumps([{"SourceFile": str(p2),
                               "DateTimeOriginal": "2024:05:01 10:20:30"}])
        ok = tools.ToolResult(rc=0, stdout=payload, stderr="", sec=0.0,
                              cmd=["exiftool"])
        log = make_log(tmp, "exif_batch")
        try:
            with mock.patch.object(metadata.tools, "which", return_value="/usr/bin/exiftool"), \
                    mock.patch.object(metadata, "STAT_BATCH_SIZE", 1), \
                    mock.patch.object(metadata.tools, "run_tool",
                                      side_effect=[RuntimeError("boom"), ok]), \
                    contextlib.redirect_stderr(io.StringIO()):
                found = metadata.exif_present_batch([p1, p2], log=log)
        finally:
            log.close()
        self.assertEqual(found, {str(p2)})
        text = (tmp / "logs" / "exif_batch.log").read_text(encoding="utf-8")
        self.assertIn("Не удалось проверить EXIF у пачки файлов", text)

    @unittest.skipUnless(which("exiftool") and which("ffmpeg"), "нужны exiftool и ffmpeg")
    def test_exif_guess_batch(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        jpg1 = tmp / "a.jpg"
        make_image(jpg1)
        run_cmd(["exiftool", "-overwrite_original",
                 "-DateTimeOriginal=2024:05:01 10:20:30",
                 "-SubSecTimeOriginal=123", str(jpg1)])
        plain = tmp / "b.jpg"
        make_image(plain)
        jpg3 = tmp / "c.jpg"
        make_image(jpg3)
        run_cmd(["exiftool", "-overwrite_original",
                 "-CreateDate=2020:02:03 04:05:06", str(jpg3)])

        result = metadata.exif_guess_batch([jpg1, plain, jpg3])
        self.assertEqual(result.get(str(jpg1)),
                         (datetime(2024, 5, 1, 10, 20, 30), 123))
        self.assertNotIn(str(plain), result)
        self.assertEqual(result.get(str(jpg3)),
                         (datetime(2020, 2, 3, 4, 5, 6), None))

    @unittest.skipUnless(which("exiftool") and which("ffmpeg"), "нужны exiftool и ffmpeg")
    def test_exif_interrupted_is_not_swallowed(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        jpg = tmp / "a.jpg"
        make_image(jpg)
        ctx = context.current()
        ctx.cancel.set()
        self.addCleanup(ctx.reset_cancel)
        with self.assertRaises(Interrupted):
            metadata.exif_guess(jpg)

    @unittest.skipUnless(sys.platform.startswith("linux") and which("stat"),
                         "нужен GNU stat (Linux)")
    def test_fs_interrupted_is_not_swallowed(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        p = tmp / "x.bin"
        p.write_bytes(b"x")
        ctx = context.current()
        ctx.cancel.set()
        self.addCleanup(ctx.reset_cancel)
        with self.assertRaises(Interrupted):
            metadata.fs_guess(p)


if __name__ == "__main__":
    unittest.main()
