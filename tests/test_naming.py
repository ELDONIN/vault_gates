import errno
import random
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from vault_gates import naming


class TestNaming(unittest.TestCase):
    def test_ext_normalization(self):
        self.assertEqual(naming.split_ext("IMG_1.JPG"), ("IMG_1", "JPG"))
        self.assertEqual(naming.split_ext("noext"), ("noext", ""))
        self.assertEqual(naming.split_ext("a.tar.gz"), ("a.tar", "gz"))
        self.assertEqual(naming.normalize_ext("JPG"), "jpeg")
        self.assertEqual(naming.normalize_ext("TIF"), "tiff")
        self.assertEqual(naming.normalize_ext("PNG"), "png")

    def test_parse_canonical(self):
        c = naming.parse_canonical("2024-05-01_10.20.30.123~_002.jpeg")
        self.assertIsNotNone(c)
        self.assertEqual(c["dt"], datetime(2024, 5, 1, 10, 20, 30))
        self.assertEqual(c["ms"], 123)
        self.assertTrue(c["mark"])
        self.assertEqual(c["counter"], 2)
        self.assertTrue(c["ext_normalized"])
        c2 = naming.parse_canonical("2024-05-01_10.20.30.JPG")
        self.assertIsNotNone(c2)
        self.assertFalse(c2["ext_normalized"])
        self.assertIsNone(naming.parse_canonical("2024-13-01_10.20.30.jpeg"))
        self.assertIsNone(naming.parse_canonical("IMG_20240501_102030.jpg"))

    def test_format_name(self):
        dt = datetime(2024, 5, 1, 10, 20, 30)
        self.assertEqual(naming.format_name(dt, None, False, None, "JPG"),
                         "2024-05-01_10.20.30.jpeg")
        self.assertEqual(naming.format_name(dt, 123, True, 2, "tif"),
                         "2024-05-01_10.20.30.123~_002.tiff")
        self.assertEqual(naming.format_name(dt, None, True, None, "jpeg", "prefix"),
                         "~2024-05-01_10.20.30.jpeg")
        self.assertEqual(naming.format_name(dt, None, False, 1000, "png"),
                         "2024-05-01_10.20.30_1000.png")

    def test_templates(self):
        cases = [
            ("Снимок экрана 2024-05-01 102030", datetime(2024, 5, 1, 10, 20, 30), None),
            ("Снимок экрана_20240501_102030", datetime(2024, 5, 1, 10, 20, 30), None),
            ("Снимок экрана 2024-05-01 10-20-30", datetime(2024, 5, 1, 10, 20, 30), None),
            ("Capture 2024-05-01 10_20_30", datetime(2024, 5, 1, 10, 20, 30), None),
            ("Capture_2024-05-01_10_20_30", datetime(2024, 5, 1, 10, 20, 30), None),
            ("Screenshot20240501-102030", datetime(2024, 5, 1, 10, 20, 30), None),
            ("Screenshot 20240501 102030", datetime(2024, 5, 1, 10, 20, 30), None),
            ("Screenshot_20240501_102030", datetime(2024, 5, 1, 10, 20, 30), None),
            ("IMG_20240501_102030", datetime(2024, 5, 1, 10, 20, 30), None),
            ("VID_20240501_102030_123", datetime(2024, 5, 1, 10, 20, 30), 123),
            ("IMG_20240501_102030_extra", datetime(2024, 5, 1, 10, 20, 30), None),
            ("IMG_20240501_10-20-30", datetime(2024, 5, 1, 10, 20, 30), None),
            ("IMG_2024-05-01_10-20-30", datetime(2024, 5, 1, 10, 20, 30), None),
            ("photo_2024-05-01_10-20-30", datetime(2024, 5, 1, 10, 20, 30), None),
            ("Video_2024-05-01-102030", datetime(2024, 5, 1, 10, 20, 30), None),
            ("2024-05-01_10:20:30_123", datetime(2024, 5, 1, 10, 20, 30), 123),
            ("2024-05-01_10:20:30", datetime(2024, 5, 1, 10, 20, 30), None),
        ]
        for stem, expected_dt, expected_ms in cases:
            with self.subTest(stem=stem):
                dt, ms, warnings = naming.date_from_name(stem)
                self.assertEqual(dt, expected_dt)
                self.assertEqual(ms, expected_ms)
                self.assertEqual(warnings, [])

    def test_invalid_date(self):
        dt, ms, warnings = naming.date_from_name("IMG_20241301_102030")
        self.assertIsNone(dt)
        self.assertIn("invalid_date", warnings)

    def test_subsec(self):
        self.assertEqual(naming.ms_from_subsec("1"), 100)
        self.assertEqual(naming.ms_from_subsec("12"), 120)
        self.assertEqual(naming.ms_from_subsec("123"), 123)
        self.assertEqual(naming.ms_from_subsec("045"), 45)
        self.assertIsNone(naming.ms_from_subsec("000"))
        # числовое значение тоже поддерживается
        self.assertEqual(naming.ms_from_subsec(123), 123)
        self.assertEqual(naming.ms_from_subsec(1), 100)

    def test_format_parse_roundtrip(self):
        rnd = random.Random(1234)
        for _ in range(200):
            dt = datetime(1990 + rnd.randrange(60), 1 + rnd.randrange(12),
                          1 + rnd.randrange(28), rnd.randrange(24),
                          rnd.randrange(60), rnd.randrange(60))
            ms = rnd.choice([None, rnd.randrange(1, 1000)])
            mark = rnd.choice([False, True])
            counter = rnd.choice([None, rnd.randrange(1, 5000)])
            pos = rnd.choice(["suffix", "prefix"])
            name = naming.format_name(dt, ms, mark, counter, "JPG", pos)
            parsed = naming.parse_canonical(name)
            self.assertIsNotNone(parsed, name)
            self.assertEqual(parsed["dt"], dt)
            self.assertEqual(parsed["ms"], ms)
            self.assertEqual(parsed["mark"], mark)
            self.assertEqual(parsed["counter"], counter)
            self.assertEqual(parsed["ext_norm"], "jpeg")
            self.assertTrue(parsed["ext_normalized"])

    def test_date_from_name_fuzz(self):
        rnd = random.Random(42)
        alphabet = "0123456789-_:. IMGVIDСнимокэранаCaptureScreenshotphoto_"
        for _ in range(300):
            stem = "".join(rnd.choice(alphabet) for _ in range(rnd.randrange(0, 40)))
            dt, ms, warnings = naming.date_from_name(stem)
            if dt is not None:
                self.assertIsInstance(dt, datetime)
            if ms is not None:
                self.assertIsInstance(ms, int)
                self.assertTrue(0 < ms < 1000)
            self.assertTrue(all(isinstance(w, str) for w in warnings))

    def test_pipeline_inputs_are_known_media(self):
        from vault_gates import photos_to_pdf
        from vault_gates.convert import jxl, mkv, opus, webp
        for exts in (jxl.INPUT_EXTS, webp.INPUT_EXTS, opus.INPUT_EXTS,
                     mkv.INPUT_EXTS, photos_to_pdf.PHOTO_EXTS):
            self.assertLessEqual(set(exts), naming.MEDIA_EXTS)
        for ext in ("jxl", "webp", "opus", "mkv"):
            self.assertIn(ext, naming.MEDIA_EXTS)

    def test_formats_registry_consistency(self):
        from vault_gates import formats
        self.assertEqual(formats.MEDIA_EXTS,
                         formats.IMAGE_EXTS | formats.VIDEO_EXTS | formats.AUDIO_EXTS)
        self.assertEqual(naming.MEDIA_EXTS, formats.MEDIA_EXTS)
        for stage, exts in formats.STAGE_INPUTS.items():
            self.assertLessEqual(set(exts), formats.MEDIA_EXTS, stage)
        self.assertLessEqual(formats.OUTPUT_EXTS, formats.MEDIA_EXTS)


class TestRenameNoClobber(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.dir = Path(self._td.name)

    def _run_case(self):
        src = self.dir / "src.jpg"
        dst = self.dir / "dst.jpg"
        src.write_bytes(b"new")
        naming.rename_no_clobber(src, dst)
        self.assertFalse(src.exists())
        self.assertEqual(dst.read_bytes(), b"new")

        src.write_bytes(b"other")
        with self.assertRaises(FileExistsError):
            naming.rename_no_clobber(src, dst)
        self.assertEqual(dst.read_bytes(), b"new")
        self.assertEqual(src.read_bytes(), b"other")

    def test_hardlink_path(self):
        self._run_case()

    def test_fallback_without_hardlink(self):
        with mock.patch.object(naming.os, "link",
                               side_effect=OSError(errno.EXDEV, "no hardlink")):
            self._run_case()


if __name__ == "__main__":
    unittest.main()
