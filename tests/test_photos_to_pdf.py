import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vault_gates import context, hdr, photos_to_pdf, tools
from vault_gates.models import Options

from tests.helpers import make_image, make_log, run_cmd, which


@unittest.skipUnless(which("magick") and which("ffmpeg"), "нужны magick и ffmpeg")
class TestPhotosToPdf(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.work = self.root / "photos_to_PDF"
        self.work.mkdir()

    def tearDown(self):
        self._td.cleanup()

    def _run(self, opts=None, name="pdf"):
        log = make_log(self.root, name)
        stats = photos_to_pdf.run(self.work, opts or Options(), log)
        log.close()
        return stats

    def test_recursive_layout(self):
        make_image(self.work / "one.png")
        make_image(self.work / "two.jpg")
        album = self.work / "album"
        album.mkdir()
        make_image(album / "p1.png")
        make_image(album / "p2.png")
        inner = album / "inner"
        inner.mkdir()
        make_image(inner / "deep.png")

        stats = self._run()
        self.assertEqual(stats.fail, 0)
        self.assertEqual(stats.ok, 4)  # one.pdf, two.pdf, inner.pdf, album.pdf

        self.assertTrue((self.work / "one.pdf").exists())
        self.assertTrue((self.work / "two.pdf").exists())
        self.assertFalse((self.work / "one.png").exists())
        self.assertFalse((self.work / "two.jpg").exists())

        self.assertTrue((album / "inner.pdf").exists())
        self.assertFalse(inner.exists())
        self.assertTrue((self.work / "album.pdf").exists())
        self.assertFalse((album / "p1.png").exists())
        self.assertFalse((album / "p2.png").exists())

        data = (self.work / "album.pdf").read_bytes()
        self.assertTrue(data.startswith(b"%PDF"))

    def test_existing_pdf_skipped(self):
        make_image(self.work / "a.png")
        (self.work / "a.pdf").write_bytes(b"old")
        stats = self._run()
        self.assertEqual(stats.skip, 1)
        self.assertTrue((self.work / "a.png").exists())
        self.assertEqual((self.work / "a.pdf").read_bytes(), b"old")

    def test_dry_run(self):
        make_image(self.work / "a.png")
        stats = self._run(Options(dry_run=True))
        self.assertEqual(stats.ok, 1)
        self.assertTrue((self.work / "a.png").exists())
        self.assertFalse((self.work / "a.pdf").exists())

    @unittest.skipUnless(which("img2pdf"), "нужен img2pdf")
    def test_no_compress(self):
        make_image(self.work / "a.png")
        stats = self._run(Options(no_compress=True), name="pdf_nc")
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        out = self.work / "a.pdf"
        self.assertTrue(out.exists())
        self.assertTrue(out.read_bytes().startswith(b"%PDF"))
        self.assertFalse((self.work / "a.png").exists())

    def test_keep_source(self):
        make_image(self.work / "a.png")
        stats = self._run(Options(keep_source=True), name="pdf_keep")
        self.assertEqual(stats.ok, 1)
        self.assertTrue((self.work / "a.png").exists())
        self.assertTrue((self.work / "a.pdf").exists())

    def test_same_stem_grouped_into_one_pdf(self):
        make_image(self.work / "a.png")
        make_image(self.work / "a.jpg")
        stats = self._run(name="pdf_group")
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue((self.work / "a.pdf").exists())
        self.assertFalse((self.work / "a.png").exists())
        self.assertFalse((self.work / "a.jpg").exists())
        self.assertEqual(stats.deleted, 2)

    def test_overwrite_replaces_pdf(self):
        make_image(self.work / "a.png")
        (self.work / "a.pdf").write_bytes(b"old")
        stats = self._run(Options(overwrite=True), name="pdf_ow")
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue((self.work / "a.pdf").read_bytes().startswith(b"%PDF"))
        self.assertFalse((self.work / "a.png").exists())

    def test_subdir_and_root_same_stem_collision(self):
        make_image(self.work / "album.jpg")
        album = self.work / "album"
        album.mkdir()
        make_image(album / "p1.png")
        stats = self._run(name="pdf_collision")
        self.assertEqual((stats.ok, stats.skip, stats.fail), (2, 0, 0))
        self.assertTrue((self.work / "album.pdf").exists())
        self.assertTrue((self.work / "album_001.pdf").exists())
        self.assertFalse((album / "p1.png").exists())
        self.assertFalse(album.exists())
        log_text = (self.root / "logs" / "pdf_collision.log").read_text(encoding="utf-8")
        self.assertIn("Конфликт имени PDF", log_text)
        self.assertIn("album_001.pdf", log_text)

    def test_resize_and_quality_options(self):
        make_image(self.work / "a.png", size="64x48")
        stats = self._run(Options(resize="16x16", pdf_quality=50), name="pdf_resize")
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue((self.work / "a.pdf").exists())

    @unittest.skipUnless(which("img2pdf") and which("cwebp"), "нужны img2pdf и cwebp")
    def test_no_compress_with_webp_and_tiff(self):
        png = self.work / "src.png"
        make_image(png)
        run_cmd(["cwebp", "-lossless", str(png), "-o", str(self.work / "p.webp")])
        run_cmd(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "color=c=red:s=32x24", "-frames:v", "1",
                 str(self.work / "t.tiff")])
        png.unlink()
        stats = self._run(Options(no_compress=True), name="pdf_nc_formats")
        self.assertEqual((stats.ok, stats.fail), (2, 0))
        for name in ("p.pdf", "t.pdf"):
            out = self.work / name
            self.assertTrue(out.exists(), name)
            self.assertTrue(out.read_bytes().startswith(b"%PDF"), name)

    def test_nested_ignore_is_skipped(self):
        make_image(self.work / "a.png")
        ignored = self.work / "sub" / "ignore"
        ignored.mkdir(parents=True)
        kept = ignored / "x.png"
        make_image(kept)
        stats = self._run(name="pdf_ignore")
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue(kept.exists())
        self.assertFalse((ignored / "x.pdf").exists())

    def test_trash_keeps_sources(self):
        make_image(self.work / "a.png")
        trash = self.root / "trash"
        stats = self._run(Options(trash_dir=trash), name="pdf_trash")
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertEqual(stats.trashed, 1)
        self.assertEqual(stats.deleted, 0)
        self.assertTrue((self.work / "a.pdf").exists())
        self.assertFalse((self.work / "a.png").exists())
        self.assertTrue((trash / "a.png").exists())


class TestPhotosToPdfWithMocks(unittest.TestCase):
    """Оркестрация этапа с замоканным magick (без внешних утилит)."""

    def test_run_builds_pdf_and_disposes_sources(self):
        previous = context.install(context.RunContext())
        self.addCleanup(context.install, previous)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "photos_to_PDF"
            work.mkdir()
            (work / "a.png").write_bytes(b"png-bytes")
            (work / "b.jpg").write_bytes(b"jpg-bytes")
            log = make_log(root, "pdf_mock")
            calls: list[list[str]] = []

            def fake_run(cmd, log=None, timeout=None):
                calls.append([str(c) for c in cmd])
                Path(str(cmd[-1])).write_bytes(b"%PDF-1.4 fake")
                return tools.ToolResult(rc=0, stdout="", stderr="", sec=0.0,
                                        cmd=[str(c) for c in cmd])

            try:
                with mock.patch.object(hdr, "classify_batch", return_value={}), \
                        mock.patch.object(tools, "require_tools"), \
                        mock.patch.object(photos_to_pdf.tools, "run_tool",
                                          side_effect=fake_run):
                    stats = photos_to_pdf.run(work, Options(jobs=1), log)
            finally:
                log.close()
            self.assertEqual((stats.ok, stats.fail, stats.deleted), (2, 0, 2))
            self.assertTrue((work / "a.pdf").exists())
            self.assertTrue((work / "b.pdf").exists())
            self.assertFalse((work / "a.png").exists())
            self.assertEqual([c[0] for c in calls], ["magick", "magick"])
            self.assertEqual(sorted(p.name for p in work.iterdir()),
                             ["a.pdf", "b.pdf"])

    def test_failed_magick_keeps_sources(self):
        previous = context.install(context.RunContext())
        self.addCleanup(context.install, previous)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "photos_to_PDF"
            work.mkdir()
            photo = work / "bad.png"
            photo.write_bytes(b"not an image")
            log = make_log(root, "pdf_mock_fail")

            def fake_run(cmd, log=None, timeout=None):
                return tools.ToolResult(rc=1, stdout="", stderr="boom", sec=0.0,
                                        cmd=[str(c) for c in cmd])

            try:
                with mock.patch.object(hdr, "classify_batch", return_value={}), \
                        mock.patch.object(tools, "require_tools"), \
                        mock.patch.object(photos_to_pdf.tools, "run_tool",
                                          side_effect=fake_run):
                    stats = photos_to_pdf.run(work, Options(jobs=1), log)
            finally:
                log.close()
            self.assertEqual((stats.ok, stats.fail, stats.deleted), (0, 1, 0))
            self.assertTrue(photo.exists())
            self.assertFalse((work / "bad.pdf").exists())
            self.assertEqual([p.name for p in work.iterdir()], ["bad.png"])


if __name__ == "__main__":
    unittest.main()
