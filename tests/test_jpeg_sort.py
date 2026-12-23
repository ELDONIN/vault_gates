"""Тесты пайплайна `!05_jpeg_sort` (jxl → jpeg и раскладка по EXIF)."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vault_gates import jpeg_sort, layout, metadata, tools
from vault_gates.cli import cli_main
from vault_gates.models import Options

from tests.helpers import make_image, make_log, run_cmd, which


def add_exif(path: Path) -> None:
    """Проставить JPEG EXIF (DateTimeOriginal) через exiftool."""
    run_cmd(["exiftool", "-q", "-q", "-overwrite_original",
             "-DateTimeOriginal=2024:05:01 10:20:30", str(path)])


def make_jxl_from_jpeg(src: Path, dst: Path, *, lossless_jpeg: bool = True) -> None:
    """JPEG → .jxl: transcoding (восстановимый) или пиксельный lossless."""
    if lossless_jpeg:
        run_cmd(["cjxl", "-q", "100", "--lossless_jpeg=1", str(src), str(dst)])
    else:
        run_cmd(["cjxl", "-d", "0", "-e", "1", "--lossless_jpeg=0",
                 str(src), str(dst)])
    src.unlink()


def make_jxl_from_png(src: Path, dst: Path) -> None:
    """PNG → .jxl без потерь (JPEG из битстрима не восстановить)."""
    run_cmd(["cjxl", "-d", "0", "-e", "1", str(src), str(dst)])
    src.unlink()


class TestJpegSortUnits(unittest.TestCase):
    """Проверки без внешних утилит."""

    def test_bucket_for_photos_by_ext(self):
        self.assertEqual(jpeg_sort.bucket_for(Path("a.jpg"), True), "with_exif")
        self.assertEqual(jpeg_sort.bucket_for(Path("a.JPEG"), True), "with_exif")
        self.assertEqual(jpeg_sort.bucket_for(Path("a.jpeg"), False), "without_exif")
        self.assertEqual(jpeg_sort.bucket_for(Path("a.jxl"), True), "with_exif")
        self.assertEqual(jpeg_sort.bucket_for(Path("a.JXL"), False), "without_exif")
        # прочие изображения и не-медиа — всегда not_jxl, даже с EXIF
        for name in ("a.png", "a.webp", "a.gif", "a.tiff", "a.heic", "note.txt", "noext"):
            self.assertEqual(jpeg_sort.bucket_for(Path(name), True), "not_jxl", name)

    def test_free_name_avoids_collisions(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = Path(td)
            (bucket / "a.jpeg").write_bytes(b"x")
            taken: set[str] = set()
            self.assertEqual(jpeg_sort._free_name(bucket / "a.jpeg", taken),
                             bucket / "a_001.jpeg")
            taken.add(jpeg_sort._key(bucket / "a_001.jpeg"))
            self.assertEqual(jpeg_sort._free_name(bucket / "a.jpeg", taken),
                             bucket / "a_002.jpeg")
            self.assertEqual(jpeg_sort._free_name(bucket / "b.jpeg", taken),
                             bucket / "b.jpeg")

    def test_discover_skips_buckets(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.jxl").write_bytes(b"x")
            (root / "sub").mkdir()
            (root / "sub" / "b.jpg").write_bytes(b"x")
            for bucket in layout.JPEG_SORT_BUCKETS:
                (root / bucket).mkdir()
                (root / bucket / "c.jxl").write_bytes(b"x")
            self.assertEqual({p.name for p in jpeg_sort.discover_all(root)},
                             {"a.jxl", "b.jpg"})
            self.assertEqual([p.name for p in jpeg_sort.discover_jxl(root)],
                             ["a.jxl"])

    def test_needs_tools(self):
        self.assertEqual(jpeg_sort._needs_tools([Path("a.jxl")]),
                         {"djxl", "exiftool"})
        self.assertEqual(jpeg_sort._needs_tools([Path("a.jpg")]), {"exiftool"})
        self.assertEqual(jpeg_sort._needs_tools([Path("a.png"), Path("b.txt")]),
                         set())

    def test_exif_present_batch_without_exiftool(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.jpg"
            p.write_bytes(b"x")
            with mock.patch.object(tools, "which", return_value=None):
                self.assertEqual(metadata.exif_present_batch([p]), set())

    def test_sort_uses_detected_exif(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "jpeg_sort"
            root.mkdir()
            exif_jpg = root / "with.jpg"
            plain_jpg = root / "plain.jpg"
            png = root / "pic.png"
            txt = root / "note.txt"
            for path in (exif_jpg, plain_jpg, png, txt):
                path.write_bytes(b"x")
            log = make_log(Path(td), "jpeg_sort", manifest=False)
            with mock.patch.object(tools, "require_tools"), \
                    mock.patch.object(metadata, "exif_present_batch",
                                      return_value={str(exif_jpg)}):
                stats = jpeg_sort.run_sort(root, Options(), log)
            log.close()
            self.assertEqual((stats.ok, stats.skip, stats.fail), (4, 0, 0))
            self.assertTrue((root / "with_exif" / "with.jpg").exists())
            self.assertTrue((root / "without_exif" / "plain.jpg").exists())
            self.assertTrue((root / "not_jxl" / "pic.png").exists())
            self.assertTrue((root / "not_jxl" / "note.txt").exists())
            self.assertFalse(exif_jpg.exists())

    def test_sort_jxl_exif_detection(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "jpeg_sort"
            root.mkdir()
            with_exif = root / "a.jxl"
            without_exif = root / "b.jxl"
            with_exif.write_bytes(b"x")
            without_exif.write_bytes(b"x")
            log = make_log(Path(td), "jpeg_sort", manifest=False)
            with mock.patch.object(tools, "require_tools"), \
                    mock.patch.object(jpeg_sort, "_jxl_has_exif",
                                      side_effect=lambda p, _log, _out=None: p.name == "a.jxl"):
                stats = jpeg_sort.run_sort(root, Options(), log)
            log.close()
            self.assertEqual((stats.ok, stats.fail), (2, 0))
            self.assertTrue((root / "with_exif" / "a.jxl").exists())
            self.assertTrue((root / "without_exif" / "b.jxl").exists())

    def test_jxl_exif_probe_timeout_and_shared_tmpdir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            files = [root / "a.jxl", root / "b.jxl"]
            for path in files:
                path.write_bytes(b"x")
            log = make_log(root, "probe")
            seen: list[dict] = []

            def fake_run(cmd, log=None, timeout=None):
                seen.append({"cmd": [str(c) for c in cmd], "timeout": timeout})
                Path(str(cmd[2])).write_bytes(b"exif")
                return tools.ToolResult(rc=0, stdout="", stderr="", sec=0.0,
                                        cmd=[str(c) for c in cmd])

            with mock.patch.object(tools, "run_tool", side_effect=fake_run):
                found = jpeg_sort._jxl_exif_paths(files, log, Options(jobs=1))
            log.close()
            self.assertEqual(found, {str(p) for p in files})
            self.assertEqual([c["timeout"] for c in seen],
                             [jpeg_sort.PROBE_TIMEOUT] * 2)
            out_dirs = {Path(c["cmd"][2]).parent for c in seen}
            self.assertEqual(len(out_dirs), 1)
            self.assertFalse(next(iter(out_dirs)).exists())

    def test_cli_missing_tool_returns_2(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["jpeg_sort"]
            work.mkdir(parents=True)
            (work / "a.jxl").write_bytes(b"x")
            err = io.StringIO()
            with mock.patch.object(tools, "which", return_value=None), \
                    contextlib.redirect_stderr(err), \
                    contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(root, ["--no-color", "jpeg_sort"])
            self.assertEqual(rc, 2)
            self.assertIn("Не найдены обязательные утилиты", err.getvalue())


@unittest.skipUnless(which("ffmpeg") and which("cjxl") and which("djxl")
                     and which("exiftool"), "нужны ffmpeg, cjxl, djxl, exiftool")
class TestJpegSortPipeline(unittest.TestCase):
    """Интеграционные прогоны с реальными cjxl/djxl/exiftool."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.work = self.root / layout.PIPELINE_DIRS["jpeg_sort"]
        self.work.mkdir(parents=True)

    def tearDown(self):
        self._td.cleanup()

    def _restore(self, opts=None):
        log = make_log(self.root, "jpeg_sort", manifest=False)
        try:
            return jpeg_sort.run_restore(self.work, opts or Options(), log)
        finally:
            log.close()

    def _sort(self, opts=None):
        log = make_log(self.root, "jpeg_sort", manifest=False)
        try:
            return jpeg_sort.run_sort(self.work, opts or Options(), log)
        finally:
            log.close()

    def _pipeline(self, opts=None):
        log = make_log(self.root, "jpeg_sort", manifest=False)
        try:
            restore = jpeg_sort.run_restore(self.work, opts or Options(), log)
            sort = jpeg_sort.run_sort(self.work, opts or Options(), log)
        finally:
            log.close()
        return restore, sort

    def test_restore_deletes_jxl_and_keeps_exif(self):
        jpg = self.work / "photo.jpg"
        make_image(jpg)
        add_exif(jpg)
        original = jpg.read_bytes()
        jxl = self.work / "photo.jxl"
        make_jxl_from_jpeg(jpg, jxl)
        stats = self._restore()
        self.assertEqual((stats.ok, stats.skip, stats.fail), (1, 0, 0))
        self.assertEqual((stats.deleted, stats.trashed), (1, 0))
        out = self.work / "photo.jpeg"
        self.assertTrue(out.exists())
        self.assertFalse(jxl.exists())
        self.assertEqual(out.read_bytes(), original)

    def test_restore_keeps_unreconstructible_jxl(self):
        png = self.work / "pic.png"
        make_image(png)
        jxl = self.work / "pic.jxl"
        make_jxl_from_png(png, jxl)
        stats = self._restore()
        self.assertEqual((stats.ok, stats.skip, stats.fail), (0, 1, 0))
        self.assertTrue(jxl.exists())
        self.assertFalse((self.work / "pic.jpeg").exists())

    def test_keep_source_and_trash(self):
        jpg = self.work / "a.jpg"
        make_image(jpg)
        make_jxl_from_jpeg(jpg, self.work / "a.jxl")
        stats = self._restore(Options(keep_source=True))
        self.assertEqual((stats.ok, stats.deleted), (1, 0))
        self.assertTrue((self.work / "a.jxl").exists())
        self.assertTrue((self.work / "a.jpeg").exists())

        jpg2 = self.work / "b.jpg"
        make_image(jpg2)
        make_jxl_from_jpeg(jpg2, self.work / "b.jxl")
        trash = self.root / "trash"
        stats = self._restore(Options(trash_dir=trash))
        self.assertEqual((stats.ok, stats.trashed, stats.deleted), (1, 1, 0))
        self.assertTrue((trash / "b.jxl").exists())
        self.assertFalse((self.work / "b.jxl").exists())
        self.assertTrue((self.work / "b.jpeg").exists())

    def test_existing_target_skip_and_overwrite(self):
        jpg = self.work / "c.jpg"
        make_image(jpg)
        jxl = self.work / "c.jxl"
        make_jxl_from_jpeg(jpg, jxl)
        target = self.work / "c.jpeg"
        target.write_bytes(b"old")
        stats = self._restore()
        self.assertEqual((stats.ok, stats.skip), (0, 1))
        self.assertEqual(target.read_bytes(), b"old")
        self.assertTrue(jxl.exists())
        stats = self._restore(Options(overwrite=True))
        self.assertEqual((stats.ok, stats.skip, stats.deleted), (1, 0, 1))
        self.assertFalse(jxl.exists())
        self.assertGreater(target.stat().st_size, 3)

    def test_pipeline_sorts_into_buckets_and_is_idempotent(self):
        # восстановимый jxl с EXIF → with_exif/*.jpeg
        jpg1 = self.work / "exif_photo.jpg"
        make_image(jpg1)
        add_exif(jpg1)
        make_jxl_from_jpeg(jpg1, self.work / "exif_photo.jxl")
        # невосстановимый jxl с EXIF → остаётся .jxl, with_exif
        jpg2 = self.work / "jxl_exif.jpg"
        make_image(jpg2)
        add_exif(jpg2)
        make_jxl_from_jpeg(jpg2, self.work / "jxl_exif.jxl", lossless_jpeg=False)
        # невосстановимый jxl без EXIF → without_exif
        png = self.work / "plain.png"
        make_image(png)
        make_jxl_from_png(png, self.work / "plain.jxl")
        # jpeg без EXIF → without_exif; jpeg с EXIF → with_exif
        make_image(self.work / "plain.jpg")
        direct = self.work / "direct.jpg"
        make_image(direct)
        add_exif(direct)
        # не-фото и прочие изображения → not_jxl
        (self.work / "note.txt").write_text("hi", encoding="utf-8")
        make_image(self.work / "pic.png")

        restore, sort = self._pipeline()
        self.assertEqual((restore.ok, restore.skip, restore.fail), (1, 2, 0))
        self.assertEqual((restore.deleted, restore.trashed), (1, 0))
        self.assertEqual((sort.ok, sort.fail), (7, 0))
        self.assertEqual(sorted(p.name for p in (self.work / "with_exif").iterdir()),
                         ["direct.jpg", "exif_photo.jpeg", "jxl_exif.jxl"])
        self.assertEqual(sorted(p.name for p in (self.work / "without_exif").iterdir()),
                         ["plain.jpg", "plain.jxl"])
        self.assertEqual(sorted(p.name for p in (self.work / "not_jxl").iterdir()),
                         ["note.txt", "pic.png"])
        self.assertEqual(sorted(p.name for p in self.work.iterdir()),
                         ["not_jxl", "with_exif", "without_exif"])

        # повторный запуск: корзины не обходятся, файлы остаются на месте
        restore2, sort2 = self._pipeline()
        self.assertEqual((restore2.ok, restore2.skip, restore2.fail), (0, 0, 0))
        self.assertEqual((sort2.ok, sort2.skip, sort2.fail), (0, 0, 0))
        self.assertTrue((self.work / "with_exif" / "exif_photo.jpeg").exists())
        self.assertTrue((self.work / "without_exif" / "plain.jxl").exists())
        self.assertTrue((self.work / "not_jxl" / "note.txt").exists())

    def test_sort_flattens_nested_and_removes_empty_dir(self):
        (self.work / "sub").mkdir()
        make_image(self.work / "dup.jpg")
        make_image(self.work / "sub" / "dup.jpg")
        stats = self._sort()
        self.assertEqual((stats.ok, stats.fail), (2, 0))
        self.assertEqual(sorted(p.name for p in (self.work / "without_exif").iterdir()),
                         ["dup.jpg", "dup_001.jpg"])
        self.assertFalse((self.work / "sub").exists())

    def test_sort_keeps_preexisting_empty_dir(self):
        (self.work / "emptydir").mkdir()
        (self.work / "sub").mkdir()
        make_image(self.work / "sub" / "a.jpg")
        stats = self._sort()
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue((self.work / "emptydir").is_dir())
        self.assertFalse((self.work / "sub").exists())

    def test_dry_run_makes_no_changes(self):
        jpg = self.work / "a.jpg"
        make_image(jpg)
        jxl_src = self.work / "b.jpg"
        make_image(jxl_src)
        make_jxl_from_jpeg(jxl_src, self.work / "b.jxl")
        (self.work / "note.txt").write_text("hi", encoding="utf-8")
        opts = Options(dry_run=True)
        restore, sort = self._pipeline(opts)
        self.assertEqual((restore.ok, restore.fail), (1, 0))
        self.assertEqual((sort.ok, sort.fail), (3, 0))
        self.assertEqual(sorted(p.name for p in self.work.iterdir()),
                         ["a.jpg", "b.jxl", "note.txt"])
        for bucket in layout.JPEG_SORT_BUCKETS:
            self.assertFalse((self.work / bucket).exists(), bucket)

    def test_cli_pipeline(self):
        jpg = self.work / "photo.jpg"
        make_image(jpg)
        add_exif(jpg)
        make_jxl_from_jpeg(jpg, self.work / "photo.jxl")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = cli_main(self.root, ["--no-color", "jpeg_sort"])
        self.assertEqual(rc, 0)
        self.assertTrue((self.work / "with_exif" / "photo.jpeg").exists())
        self.assertTrue((self.root / layout.FOLDER_LOGS / "jpeg_sort.log").exists())
        self.assertFalse(list((self.root / layout.FOLDER_LOGS).glob("*.jsonl")))
        self.assertIn("with_exif", out.getvalue())


if __name__ == "__main__":
    unittest.main()

