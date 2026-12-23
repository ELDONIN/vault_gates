import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from vault_gates import context, layout, tools
from vault_gates.cli import (PIPELINE_ORDER, build_parser, cli_main,
                             describe_stage_plan, options_from_args, startup_banner)
from vault_gates.models import Options

from tests.helpers import make_image, run_cli, which

PROJECT_ROOT = Path(__file__).resolve().parent.parent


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
            self.assertTrue((custom / "rename.log").exists())
            self.assertFalse((root / layout.FOLDER_LOGS).exists())

    def test_prefix_protect_disabled(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename"]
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
            work = root / layout.PIPELINE_DIRS["rename"]
            work.mkdir()
            (work / "IMG_20240102_030405.jpg").write_bytes(b"x")
            rc = cli_main(root, ["--no-color", "--mark-policy", "all", "rename"])
            self.assertEqual(rc, 0)
            self.assertTrue((work / "2024-01-02_03.04.05~.jpeg").exists())

    def test_min_date_option(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename"]
            work.mkdir()
            (work / "IMG_19850102_030405.jpg").write_bytes(b"x")
            self.assertEqual(cli_main(root, ["--no-color", "rename"]), 0)
            self.assertTrue((work / "1985-01-02_03.04.05~.jpeg").exists())

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename"]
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
            work = root / layout.PIPELINE_DIRS["rename_jxl_opus_mkv"]
            work.mkdir(parents=True)
            (work / "a.jpg").write_bytes(b"x")
            err = io.StringIO()
            with mock.patch.object(tools, "which", return_value=None), \
                    contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(root, ["--no-color", "rename_jxl_opus_mkv"])
            self.assertEqual(rc, 2)
            self.assertIn("Не найдены обязательные утилиты", err.getvalue())
            self.assertIn("ошибка:", err.getvalue())

    @unittest.skipUnless(which("magick"), "нужен magick")
    def test_fail_count_returns_1(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["photos_to_PDF"]
            work.mkdir(parents=True)
            (work / "bad.png").write_bytes(b"not an image")
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                rc = cli_main(root, ["--no-color", "photos_to_PDF"])
            self.assertEqual(rc, 1)

    def test_log_level_case_insensitive(self):
        args = build_parser().parse_args(["--log-level", "debug"])
        self.assertEqual(args.log_level, "DEBUG")

    def test_image_defaults_and_flag_mapping(self):
        parser = build_parser()
        defaults = parser.parse_args([])
        self.assertFalse(defaults.lossy)
        self.assertFalse(defaults.lossless)
        self.assertIsNone(defaults.quality)
        self.assertIsNone(defaults.distance)
        root = Path("/tmp/vault_gates_root")
        opts = options_from_args(parser.parse_args([]), root)
        self.assertTrue(opts.jxl_lossy)
        self.assertFalse(opts.webp_lossy)
        opts = options_from_args(parser.parse_args(["--lossy"]), root)
        self.assertTrue(opts.jxl_lossy)
        self.assertTrue(opts.webp_lossy)
        opts = options_from_args(parser.parse_args(["--lossless"]), root)
        self.assertFalse(opts.jxl_lossy)
        self.assertFalse(opts.webp_lossy)

    def test_lossy_and_lossless_are_mutually_exclusive(self):
        with tempfile.TemporaryDirectory() as td:
            with contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(Path(td), ["--no-color", "--lossy", "--lossless", "rename"])
            self.assertEqual(rc, 2)

    def test_encoding_plan_defaults(self):
        jxl_plan = describe_stage_plan("rename_jxl_opus_mkv", Options())
        self.assertIn("изображения → JPEG XL: с потерями, d=1, effort 7", jxl_plan)
        self.assertIn("аудио → Opus: 128k, VBR on", jxl_plan)
        self.assertIn("видео → MKV: HEVC crf 24, preset medium", jxl_plan)
        webp_plan = describe_stage_plan("rename_webp_opus_mkv", Options())
        self.assertIn("изображения → WebP: без потерь, z=6", webp_plan)
        self.assertNotIn("с потерями", webp_plan)
        self.assertEqual(describe_stage_plan("rename", Options()),
                         "переименование (кодирования нет)")
        self.assertIn("JPEG quality 70", describe_stage_plan("photos_to_PDF", Options()))
        jpeg_sort_plan = describe_stage_plan("jpeg_sort", Options())
        self.assertIn("JPEG XL → JPEG: восстановление из битстрима", jpeg_sort_plan)
        self.assertIn("with_exif", jpeg_sort_plan)
        self.assertIn("without_exif", jpeg_sort_plan)
        self.assertIn("not_jxl", jpeg_sort_plan)
        self.assertIn("кодирования нет", describe_stage_plan("rename_add_~", Options()))
        self.assertIn("кодирования нет", describe_stage_plan("rename_remove_~", Options()))

    def test_encoding_plan_reflects_options(self):
        self.assertIn("JPEG XL: без потерь",
                      describe_stage_plan("rename_jxl_opus_mkv", Options(jxl_lossy=False)))
        self.assertIn("пиксельный",
                      describe_stage_plan("rename_jxl_opus_mkv",
                                          Options(jxl_lossy=False, no_lossless_jpeg=True)))
        self.assertIn("d=2", describe_stage_plan("rename_jxl_opus_mkv",
                                                 Options(distance=2.0)))
        self.assertIn("q=85", describe_stage_plan("rename_jxl_opus_mkv",
                                                  Options(quality=85)))
        self.assertIn("WebP: с потерями, q=90, method 4",
                      describe_stage_plan("rename_webp_opus_mkv", Options(webp_lossy=True)))
        self.assertIn("WebP: с потерями, q=85, method 6",
                      describe_stage_plan("rename_webp_opus_mkv",
                                          Options(webp_lossy=True, quality=85,
                                                  webp_method=6)))
        pdf = describe_stage_plan("photos_to_PDF",
                                  Options(pdf_quality=50, resize="100x100"))
        self.assertIn("JPEG quality 50", pdf)
        self.assertIn("ресайз до 100x100", pdf)
        self.assertIn("без потерь (img2pdf)",
                      describe_stage_plan("photos_to_PDF", Options(no_compress=True)))

    def test_startup_banner_lists_folders(self):
        pipelines = [("rename", Path("/x/!03_rename")),
                     ("photos_to_PDF", Path("/x/!04_photos_to_PDF"))]
        lines = startup_banner(pipelines, Options())
        self.assertEqual(lines[0], "Что и как кодируется:")
        self.assertEqual(lines[1], "  !03_rename: переименование (кодирования нет)")
        self.assertIn("  !04_photos_to_PDF: фото → PDF: JPEG quality 70", lines[2])

    def test_startup_banner_printed_before_work(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli_main(root, ["--dry-run", "--no-color", "rename"])
            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertIn("Что и как кодируется:", text)
            self.assertIn("!03_rename: переименование (кодирования нет)", text)
            self.assertLess(text.index("Что и как кодируется:"),
                            text.index("Итого за запуск"))

    def test_default_pipeline_order_matches_folder_numbers(self):
        # !03_rename (пайплайн rename) выполняется третьим — порядок как в нумерации папок
        self.assertEqual(PIPELINE_ORDER, ["rename_jxl_opus_mkv", "rename_webp_opus_mkv",
                                          "rename", "photos_to_PDF",
                                          "jpeg_sort", "rename_add_~", "rename_remove_~"])
        folders = [layout.PIPELINE_DIRS[name] for name in PIPELINE_ORDER]
        self.assertEqual(folders, sorted(folders))

    def test_log_format_and_quiet_options(self):
        parser = build_parser()
        self.assertEqual(parser.parse_args([]).log_format, "text")
        args = parser.parse_args(["--log-format", "jsonl", "--quiet"])
        self.assertEqual(args.log_format, "jsonl")
        self.assertTrue(args.quiet)
        self.assertFalse(parser.parse_args([]).quiet)
        with tempfile.TemporaryDirectory() as td:
            with contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(Path(td), ["--log-format", "bogus", "rename"]), 2)

    def test_table_style_option(self):
        parser = build_parser()
        self.assertEqual(parser.parse_args([]).table_style, "auto")
        self.assertEqual(parser.parse_args(["--table-style", "box"]).table_style, "box")
        with tempfile.TemporaryDirectory() as td:
            with contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(Path(td), ["--table-style", "bogus", "rename"]), 2)

    def test_table_style_box_prints_frames(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename"]
            work.mkdir()
            (work / "IMG_20240102_030405.jpg").write_bytes(b"x")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli_main(root, ["--no-color", "--table-style", "box", "rename"])
            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertIn("╭─ rename ─", text)
            self.assertNotIn("(!03_rename)", text)
            self.assertIn("Итого за запуск", text)
            self.assertIn("пайплайн", text)
            self.assertIn("этап", text)
            self.assertIn("│", text)
            # в табличном режиме построчные строки статистики и заголовки этапов не печатаются
            self.assertNotIn("ok=1 skip=0 fail=0", text)
            self.assertNotIn("▸", text)
            self.assertNotIn("── rename", text)

    def test_table_style_auto_is_plain_when_not_tty(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli_main(root, ["--dry-run", "--no-color", "rename"])
            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertNotIn("╭", text)
            self.assertIn("Итого за запуск", text)
            # отдельных заголовков пайплайна/этапов в консоли нет и в plain-режиме
            self.assertNotIn("──", text)
            self.assertNotIn("▸", text)

    def test_cli_jsonl_log(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(root, ["--dry-run", "--no-color",
                                     "--log-format", "jsonl", "rename"])
            self.assertEqual(rc, 0)
            logs = list((root / layout.FOLDER_LOGS).glob("*.log"))
            self.assertEqual([p.name for p in logs], ["rename.log"])
            records = [json.loads(line) for line in
                       logs[0].read_text(encoding="utf-8").splitlines()]
            self.assertTrue(records)
            for rec in records:
                self.assertIn("ts", rec)
                self.assertIn("kind", rec)
                self.assertIn("level", rec)
                self.assertIn("msg", rec)
            kinds = {r["kind"] for r in records}
            self.assertIn("header", kinds)
            self.assertIn("stage", kinds)
            self.assertIn("stat", kinds)

    def test_quiet_suppresses_stdout(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli_main(root, ["--dry-run", "--no-color", "--quiet", "rename"])
            self.assertEqual(rc, 0)
            self.assertEqual(out.getvalue(), "")

    def test_verbose_shows_file_events(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename"]
            work.mkdir()
            (work / "IMG_20240102_030405.jpg").write_bytes(b"x")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli_main(root, ["--no-color", "-v", "rename"])
            self.assertEqual(rc, 0)
            self.assertIn("RENAMED", out.getvalue())

    def test_log_tool_output_option(self):
        args = build_parser().parse_args(["--log-tool-output", "full"])
        self.assertEqual(args.log_tool_output, "full")
        with tempfile.TemporaryDirectory() as td:
            rc = cli_main(Path(td), ["--log-tool-output", "bogus", "rename"])
            self.assertEqual(rc, 2)

    def test_log_max_size_option(self):
        self.assertEqual(build_parser().parse_args([]).log_max_size, 50_000_000)
        for text, expected in (("50M", 50_000_000), ("50MB", 50_000_000),
                               ("512K", 512_000), ("1G", 1_000_000_000), ("0", 0)):
            args = build_parser().parse_args(["--log-max-size", text])
            self.assertEqual(args.log_max_size, expected, text)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for bad in ("bogus", "-1", "50X"):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(cli_main(root, ["--log-max-size", bad, "rename"]), 2)

    def test_legacy_logs_removed_and_current_truncated(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / layout.FOLDER_LOGS
            log_dir.mkdir()
            old_log = log_dir / "rename_20240101_000000.log"
            old_man = log_dir / "rename_20240101_000000.jsonl"
            old_log.write_bytes(b"x" * 60_000)
            old_man.write_bytes(b"x" * 60_000)
            foreign = log_dir / "notes.txt"
            foreign.write_bytes(b"x" * 60_000)
            current = log_dir / "rename.log"
            current.write_bytes(("[2024-01-01 00:00:00] [INFO] старый запуск\n" * 2000)
                                .encode("utf-8"))
            with contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(root, ["--dry-run", "--no-color",
                                     "--log-max-size", "10K", "rename"])
            self.assertEqual(rc, 0)
            self.assertFalse(old_log.exists())
            self.assertFalse(old_man.exists())
            self.assertTrue(foreign.exists())
            self.assertLessEqual(current.stat().st_size, 10_000)
            text = current.read_text(encoding="utf-8")
            self.assertIn("лог обрезан по лимиту", text)
            self.assertIn("запуск", text)

    def test_dry_run_does_not_create_workdirs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rc = cli_main(root, ["--dry-run", "--no-color", "rename"])
            self.assertEqual(rc, 0)
            self.assertFalse((root / layout.PIPELINE_DIRS["rename"]).exists())
            self.assertTrue((root / layout.FOLDER_LOGS).is_dir())

    def test_duplicate_folders_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rc = cli_main(root, ["--dry-run", "--no-color", "rename", "rename"])
            self.assertEqual(rc, 0)
            logs = list((root / layout.FOLDER_LOGS).glob("*.log"))
            self.assertEqual([p.name for p in logs], ["rename.log"])


@unittest.skipUnless(which("ffmpeg") and which("cjxl") and which("djxl"),
                     "нужны ffmpeg, cjxl, djxl")
class TestCli(unittest.TestCase):
    def test_end_to_end_pipeline(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename_jxl_opus_mkv"]
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            ignore = root / layout.FOLDER_IGNORE
            ignore.mkdir()
            (ignore / "x.jpg").write_bytes(b"keep")

            rc = cli_main(root, ["--no-color"])
            self.assertEqual(rc, 0)
            files = sorted(p.name for p in work.iterdir())
            self.assertEqual(files, ["2024-01-02_03.04.05.jxl"])
            self.assertTrue((ignore / "x.jpg").exists())
            for name in PIPELINE_ORDER:
                self.assertTrue((root / layout.PIPELINE_DIRS[name]).is_dir(), name)
            self.assertTrue((root / layout.FOLDER_IGNORE).is_dir())
            self.assertTrue((root / layout.FOLDER_LOGS).is_dir())

            logs = list((root / layout.FOLDER_LOGS).glob("rename_jxl_opus_mkv.log"))
            manifests = list((root / layout.FOLDER_LOGS).glob("rename_jxl_opus_mkv.jsonl"))
            self.assertTrue(logs)
            self.assertTrue(manifests)
            log_text = logs[0].read_text(encoding="utf-8")
            self.assertIn("[INFO]", log_text)
            self.assertIn("cjxl", log_text)

    def test_dry_run_makes_no_changes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename_jxl_opus_mkv"]
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            rc = cli_main(root, ["--dry-run", "--no-color", "rename_jxl_opus_mkv"])
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(p.name for p in work.iterdir()),
                             ["IMG_20240102_030405.jpg"])
            self.assertFalse(list((root / layout.FOLDER_LOGS).glob("*.jsonl")))

    def test_unknown_folder(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rc = cli_main(root, ["--no-color", "bogus"])
            self.assertEqual(rc, 2)

    def test_trash_keeps_sources(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename_jxl_opus_mkv"]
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
            self.assertTrue((root / layout.FOLDER_TRASH / "2024-01-02_03.04.05.jpeg").exists())

    def test_lossy_deletes_source_by_default(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename_jxl_opus_mkv"]
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            rc = cli_main(root, ["--no-color", "--lossy", "--no-size-check",
                                 "rename_jxl_opus_mkv"])
            self.assertEqual(rc, 0)
            self.assertTrue((work / "2024-01-02_03.04.05.jxl").exists())
            self.assertFalse((work / "2024-01-02_03.04.05.jpeg").exists())
            self.assertFalse((root / layout.FOLDER_TRASH / "2024-01-02_03.04.05.jpeg").exists())

    def test_default_jxl_is_lossy_d1(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename_jxl_opus_mkv"]
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli_main(root, ["--no-color", "rename_jxl_opus_mkv"])
            self.assertEqual(rc, 0)
            self.assertTrue((work / "2024-01-02_03.04.05.jxl").exists())
            self.assertIn("JPEG XL: с потерями, d=1, effort 7", out.getvalue())
            log_text = (root / layout.FOLDER_LOGS / "rename_jxl_opus_mkv.log").read_text(
                encoding="utf-8")
            self.assertIn("-d 1", log_text)
            self.assertIn("Кодирование:", log_text)

    def test_lossless_flag_gives_lossless_jxl(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename_jxl_opus_mkv"]
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli_main(root, ["--no-color", "--lossless", "rename_jxl_opus_mkv"])
            self.assertEqual(rc, 0)
            self.assertTrue((work / "2024-01-02_03.04.05.jxl").exists())
            self.assertIn("JPEG XL: без потерь", out.getvalue())
            log_text = (root / layout.FOLDER_LOGS / "rename_jxl_opus_mkv.log").read_text(
                encoding="utf-8")
            self.assertIn("--lossless_jpeg=1", log_text)

    def test_total_summary_printed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename"]
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(root, ["--no-color", "rename"])
            self.assertEqual(rc, 0)
            text = buf.getvalue()
            self.assertIn("Итого за запуск", text)
            self.assertIn("пайплайн", text)
            self.assertIn("Переименование (!03_rename)", text)
            self.assertIn("Готово за", text)


@unittest.skipUnless(which("ffmpeg") and which("cwebp"), "нужны ffmpeg и cwebp")
class TestCliWebp(unittest.TestCase):
    def test_end_to_end_webp_pipeline(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename_webp_opus_mkv"]
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli_main(root, ["--no-color", "rename_webp_opus_mkv"])
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(p.name for p in work.iterdir()),
                             ["2024-01-02_03.04.05.webp"])
            self.assertIn("WebP: без потерь, z=6", out.getvalue())
            log_text = (root / layout.FOLDER_LOGS / "rename_webp_opus_mkv.log").read_text(
                encoding="utf-8")
            self.assertIn("-lossless", log_text)

    def test_lossy_webp_deletes_source_by_default(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename_webp_opus_mkv"]
            work.mkdir(parents=True)
            make_image(work / "IMG_20240102_030405.jpg")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli_main(root, ["--no-color", "--lossy", "--no-size-check",
                                     "rename_webp_opus_mkv"])
            self.assertEqual(rc, 0)
            self.assertTrue((work / "2024-01-02_03.04.05.webp").exists())
            self.assertFalse((root / layout.FOLDER_TRASH / "2024-01-02_03.04.05.jpeg").exists())
            self.assertIn("WebP: с потерями, q=90, method 4", out.getvalue())
            log_text = (root / layout.FOLDER_LOGS / "rename_webp_opus_mkv.log").read_text(
                encoding="utf-8")
            self.assertIn("-q 90", log_text)


class TestReadmeOptions(unittest.TestCase):
    """Сверка опций CLI с таблицами README (документация не отстаёт от кода)."""

    def _readme_option_names(self) -> set[str]:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        names: set[str] = set()
        for line in readme.splitlines():
            if not line.startswith("|"):
                continue
            first_cell = line.split("|")[1].strip()
            if "`" not in first_cell:
                continue
            names.update(re.findall(r"--[a-z][a-z0-9-]+", first_cell))
        return names

    def _parser_options(self) -> set[str]:
        names: set[str] = set()
        for action in build_parser()._actions:
            names.update(action.option_strings)
        return names

    def test_readme_does_not_mention_unknown_options(self):
        unknown = sorted(self._readme_option_names() - self._parser_options())
        self.assertEqual(unknown, [], f"README упоминает неизвестные опции: {unknown}")

    def test_all_long_options_are_documented(self):
        known = {opt for opt in self._parser_options() if opt.startswith("--")}
        missing = sorted(known - self._readme_option_names() - {"--help"})
        self.assertEqual(missing, [], f"Опции нет в README: {missing}")

    def test_run_cli_helper_captures_output(self):
        with tempfile.TemporaryDirectory() as td:
            rc, out, err = run_cli(Path(td), ["--version"])
        self.assertEqual(rc, 0)
        self.assertIn("vault_gates", out)
        self.assertEqual(err, "")


class TestModuleEntry(unittest.TestCase):
    """Точка входа `python3 -m vault_gates` (vault_gates/__main__.py)."""

    def test_version(self):
        res = subprocess.run([sys.executable, "-m", "vault_gates", "--version"],
                             cwd=PROJECT_ROOT, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("vault_gates", res.stdout)

    def test_cwd_is_dropbox_root(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = {**os.environ, "PYTHONPATH": str(PROJECT_ROOT)}
            res = subprocess.run(
                [sys.executable, "-m", "vault_gates", "--dry-run", "--no-color", "rename"],
                cwd=root, env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue((root / layout.FOLDER_LOGS / "rename.log").exists())


if __name__ == "__main__":
    unittest.main()
