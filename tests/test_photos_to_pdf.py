import tempfile
import unittest
from pathlib import Path

from vault_gates import photos_to_pdf
from vault_gates.models import Options

from tests.helpers import make_image, make_log, which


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

    def test_legacy_layout(self):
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


if __name__ == "__main__":
    unittest.main()
