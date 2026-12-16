import contextlib
import io
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from vault_gates import context, tools
from vault_gates.cli import _log_base, build_parser, cli_main, PIPELINE_ORDER

from tests.helpers import make_image, which


class TestCliValidation(unittest.TestCase):
    def test_invalid_option_ranges(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(cli_main(root, ["--no-color", "-q", "200", "rename"]), 2)
            self.assertEqual(cli_main(root, ["--no-color", "-e", "0", "rename"]), 2)
            self.assertEqual(cli_main(root, ["--no-color", "--crf", "52", "rename"]), 2)
            self.assertEqual(cli_main(root, ["--no-color", "-r", "bad", "photos_to_PDF"]), 2)
            self.assertEqual(
                cli_main(root, ["--no-color", "--future-skew", "-1", "rename"]), 2)
            self.assertEqual(cli_main(root, ["--no-color", "-j", "33", "rename"]), 2)

    def test_process_limit_restored_after_run(self):
        old = context.current().process_limit
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rc = cli_main(root, ["--dry-run", "--no-color", "-j", "1", "rename"])
            self.assertEqual(rc, 0)
        self.assertEqual(context.current().process_limit, old)

    def test_version(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(Path(tempfile.gettempdir()), ["--version"])
        self.assertEqual(rc, 0)
        self.assertIn("vault_gates", buf.getvalue())

    def test_log_dir_option(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            custom = root / "mylogs"
            rc = cli_main(root, ["--dry-run", "--no-color", "--log-dir", str(custom), "rename"])
            self.assertEqual(rc, 0)
            self.assertTrue(list(custom.glob("rename_*.log")))
            self.assertFalse((root / "logs").exists())

    def test_log_base_uniqueness(self):
        with tempfile.TemporaryDirectory() as td:
            log_dir = Path(td)
            (log_dir / "rename_20240101_000000.log").write_text("x", encoding="utf-8")
            self.assertEqual(_log_base(log_dir, "rename", "20240101_000000"),
                             "rename_20240101_000000_2")
            (log_dir / "rename_20240101_000000_2.jsonl").write_text("x", encoding="utf-8")
            self.assertEqual(_log_base(log_dir, "rename", "20240101_000000"),
                             "rename_20240101_000000_3")

    def test_prefix_protect_disabled(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename"
            work.mkdir()
            p = work / "ns_holiday.png"
            p.write_bytes(b"x")
            ts = datetime(2010, 1, 1, 12, 0, 0).timestamp()
            os.utime(p, ns=(int(ts) * 1_000_000_000,) * 2)
            self.assertEqual(cli_main(root, ["--no-color", "rename"]), 0)
            self.assertTrue(p.exists())
            self.assertEqual(
                cli_main(root, ["--no-color", "--prefix-protect", "", "rename"]), 0)
            self.assertTrue((work / "2010-01-01_12.00.00~.png").exists())

    def test_mark_policy_all(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename"
            work.mkdir()
            (work / "IMG_20240102_030405.jpg").write_bytes(b"x")
            rc = cli_main(root, ["--no-color", "--mark-policy", "all", "rename"])
            self.assertEqual(rc, 0)
            self.assertTrue((work / "2024-01-02_03.04.05~.jpeg").exists())

    def test_min_date_option(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename"
            work.mkdir()
            (work / "IMG_19850102_030405.jpg").write_bytes(b"x")
            self.assertEqual(cli_main(root, ["--no-color", "rename"]), 0)
            self.assertTrue((work / "1985-01-02_03.04.05~.jpeg").exists())

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename"
            work.mkdir()
            (work / "IMG_19850102_030405.jpg").write_bytes(b"x")
            self.assertEqual(
                cli_main(root, ["--no-color", "--min-date", "1980-01-01", "rename"]), 0)
            self.assertTrue((work / "1985-01-02_03.04.05.jpeg").exists())

    def test_irrelevant_option_warning(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(root, ["--dry-run", "--no-color", "--pdf-quality", "55",
                                     "rename"])
            self.assertEqual(rc, 0)
            self.assertIn("не применяется", err.getvalue())
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(root, ["--dry-run", "--no-color", "rename"])
            self.assertEqual(rc, 0)
            self.assertNotIn("не применяется", err.getvalue())

    def test_missing_tool_returns_2(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_jxl_opus_mkv"
            work.mkdir(parents=True)
            (work / "a.jpg").write_bytes(b"x")
            err = io.StringIO()
            with mock.patch.object(tools, "which", return_value=None), \
                    contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(root, ["--no-color", "rename_jxl_opus_mkv"])
            self.assertEqual(rc, 2)
            self.assertIn("Не найдены обязательные утилиты", err.getvalue())

    @unittest.skipUnless(which("magick"), "нужен magick")
    def test_fail_count_returns_1(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "photos_to_PDF"
            work.mkdir(parents=True)
            (work / "bad.png").write_bytes(b"not an image")
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                rc = cli_main(root, ["--no-color", "photos_to_PDF"])
            self.assertEqual(rc, 1)

    def test_log_level_case_insensitive(self):
        args = build_parser().parse_args(["--log-level", "debug"])
        self.assertEqual(args.log_level, "DEBUG")

    def test_log_tool_output_option(self):
        args = build_parser().parse_args(["--log-tool-output", "full"])
        self.assertEqual(args.log_tool_output, "full")
        with tempfile.TemporaryDirectory() as td:
            rc = cli_main(Path(td), ["--log-tool-output", "bogus", "rename"])
            self.assertEqual(rc, 2)

    def test_dry_run_does_not_create_workdirs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rc = cli_main(root, ["--dry-run", "--no-color", "rename"])
            self.assertEqual(rc, 0)
            self.assertFalse((root / "rename").exists())
            self.assertTrue((root / "logs").is_dir())

    def test_duplicate_folders_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rc = cli_main(root, ["--dry-run", "--no-color", "rename", "rename"])
            self.assertEqual(rc, 0)
            logs = list((root / "logs").glob("rename_*.log"))
            self.assertEqual(len(logs), 1)


@unittest.skipUnless(which("ffmpeg") and which("cjxl") and which("djxl"),
                     "нужны ffmpeg, cjxl, djxl")
class TestCli(unittest.TestCase):
    def test_end_to_end_pipeline(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_jxl_opus_mkv"
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            ignore = root / "ignore"
            ignore.mkdir()
            (ignore / "x.jpg").write_bytes(b"keep")

            rc = cli_main(root, ["--no-color"])
            self.assertEqual(rc, 0)
            files = sorted(p.name for p in work.iterdir())
            self.assertEqual(files, ["2024-01-02_03.04.05.jxl"])
            self.assertTrue((ignore / "x.jpg").exists())
            for name in PIPELINE_ORDER + ["ignore", "logs"]:
                self.assertTrue((root / name).is_dir(), name)

            logs = list((root / "logs").glob("rename_jxl_opus_mkv_*.log"))
            manifests = list((root / "logs").glob("rename_jxl_opus_mkv_*.jsonl"))
            self.assertTrue(logs)
            self.assertTrue(manifests)
            log_text = logs[0].read_text(encoding="utf-8")
            self.assertIn("[INFO]", log_text)
            self.assertIn("cjxl", log_text)

    def test_dry_run_makes_no_changes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_jxl_opus_mkv"
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            rc = cli_main(root, ["--dry-run", "--no-color", "rename_jxl_opus_mkv"])
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(p.name for p in work.iterdir()),
                             ["IMG_20240102_030405.jpg"])
            self.assertFalse(list((root / "logs").glob("*.jsonl")))

    def test_unknown_folder(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rc = cli_main(root, ["--no-color", "bogus"])
            self.assertEqual(rc, 2)

    def test_trash_keeps_sources(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_jxl_opus_mkv"
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(root, ["--no-color", "--trash", "rename_jxl_opus_mkv"])
            self.assertEqual(rc, 0)
            self.assertIn("исходники: в корзину 1", buf.getvalue())
            self.assertTrue((work / "2024-01-02_03.04.05.jxl").exists())
            self.assertEqual(sorted(p.name for p in work.iterdir()),
                             ["2024-01-02_03.04.05.jxl"])
            self.assertTrue((root / "trash" / "2024-01-02_03.04.05.jpeg").exists())

    def test_lossy_enables_trash_by_default(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_jxl_opus_mkv"
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            rc = cli_main(root, ["--no-color", "--lossy", "--no-size-check",
                                 "rename_jxl_opus_mkv"])
            self.assertEqual(rc, 0)
            self.assertTrue((work / "2024-01-02_03.04.05.jxl").exists())
            self.assertFalse((work / "2024-01-02_03.04.05.jpeg").exists())
            self.assertTrue((root / "trash" / "2024-01-02_03.04.05.jpeg").exists())

    def test_total_summary_printed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename"
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(root, ["--no-color", "rename"])
            self.assertEqual(rc, 0)
            self.assertIn("Итого за запуск", buf.getvalue())


@unittest.skipUnless(which("ffmpeg") and which("cwebp"), "нужны ffmpeg и cwebp")
class TestCliWebp(unittest.TestCase):
    def test_end_to_end_webp_pipeline(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_webp_opus_mkv"
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            rc = cli_main(root, ["--no-color", "rename_webp_opus_mkv"])
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(p.name for p in work.iterdir()),
                             ["2024-01-02_03.04.05.webp"])

    def test_lossy_webp_enables_trash(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_webp_opus_mkv"
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            rc = cli_main(root, ["--no-color", "--lossy", "--no-size-check",
                                 "rename_webp_opus_mkv"])
            self.assertEqual(rc, 0)
            self.assertTrue((work / "2024-01-02_03.04.05.webp").exists())
            self.assertTrue((root / "trash" / "2024-01-02_03.04.05.jpeg").exists())


if __name__ == "__main__":
    unittest.main()
