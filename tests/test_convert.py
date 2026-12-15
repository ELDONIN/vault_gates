import json
import tempfile
import unittest
from pathlib import Path

from vault_gates import fsutil
from vault_gates.convert import jxl, mkv, opus, webp
from vault_gates.models import Options

from tests.helpers import make_apng, make_audio, make_image, make_log, make_video, run_cmd, which


@unittest.skipUnless(which("ffmpeg") and which("cjxl") and which("djxl"),
                     "нужны ffmpeg, cjxl, djxl")
class TestJxl(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.work = self.root / "rename_jxl_opus_mkv"
        self.work.mkdir()

    def tearDown(self):
        self._td.cleanup()

    def _run(self, opts=None):
        log = make_log(self.root, "jxl")
        stats = jxl.run(self.work, opts or Options(), log)
        log.close()
        return stats

    def test_lossless_jpeg_transcode(self):
        jpg = self.work / "a.jpg"
        make_image(jpg)
        original = jpg.read_bytes()
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        out = self.work / "a.jxl"
        self.assertTrue(out.exists())
        self.assertFalse(jpg.exists())
        restored = self.root / "restored.jpg"
        run_cmd(["djxl", str(out), str(restored)])
        self.assertEqual(restored.read_bytes(), original)

    def test_lossy_and_keep_source(self):
        jpg = self.work / "b.jpg"
        make_image(jpg)
        stats = self._run(Options(keep_source=True, lossy=True, quality=80))
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue(jpg.exists())
        self.assertTrue((self.work / "b.jxl").exists())

    def test_existing_target_skipped(self):
        jpg = self.work / "c.jpg"
        make_image(jpg)
        (self.work / "c.jxl").write_bytes(b"existing")
        stats = self._run()
        self.assertEqual(stats.skip, 1)
        self.assertTrue(jpg.exists())
        self.assertEqual((self.work / "c.jxl").read_bytes(), b"existing")


@unittest.skipUnless(which("ffmpeg") and which("cwebp") and which("dwebp"),
                     "нужны ffmpeg, cwebp, dwebp")
class TestWebp(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.work = self.root / "rename_webp_opus_mkv"
        self.work.mkdir()

    def tearDown(self):
        self._td.cleanup()

    def _run(self, opts=None):
        log = make_log(self.root, "webp")
        stats = webp.run(self.work, opts or Options(), log)
        log.close()
        return stats

    def test_lossless_png(self):
        png = self.work / "a.png"
        make_image(png)
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        out = self.work / "a.webp"
        self.assertTrue(out.exists())
        self.assertFalse(png.exists())
        import subprocess
        r = subprocess.run(["dwebp", str(out), "-o", str(self.root / "chk.png")],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)

    def test_apng_is_skipped(self):
        png = self.work / "anim.png"
        make_apng(png)
        self.assertTrue(fsutil.is_animated_png(png))
        stats = self._run()
        self.assertEqual(stats.skip, 1)
        self.assertTrue(png.exists())
        self.assertFalse((self.work / "anim.webp").exists())

    @unittest.skipUnless(which("cjxl"), "нужен cjxl")
    def test_jxl_input_decoded(self):
        png = self.work / "src.png"
        make_image(png)
        run_cmd(["cjxl", "-d", "0", "-e", "1", str(png), str(self.work / "src.jxl")])
        png.unlink()
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue((self.work / "src.webp").exists())
        self.assertFalse((self.work / "src.jxl").exists())


@unittest.skipUnless(which("ffmpeg"), "нужен ffmpeg")
class TestOpus(unittest.TestCase):
    def test_audio_to_opus(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_jxl_opus_mkv"
            work.mkdir()
            wav = work / "a.wav"
            make_audio(wav)
            log = make_log(root, "opus")
            stats = opus.run(work, Options(), log)
            log.close()
            self.assertEqual((stats.ok, stats.fail), (1, 0))
            self.assertTrue((work / "a.opus").exists())
            self.assertFalse(wav.exists())


@unittest.skipUnless(which("ffmpeg") and which("ffprobe"), "нужны ffmpeg и ffprobe")
class TestMkv(unittest.TestCase):
    def test_video_to_mkv_and_skip_second_run(self):
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_jxl_opus_mkv"
            work.mkdir()
            mp4 = work / "clip.mp4"
            make_video(mp4)
            log = make_log(root, "mkv")
            stats = mkv.run(work, Options(no_size_check=True), log)
            log.close()
            self.assertEqual((stats.ok, stats.fail), (1, 0))
            out = work / "clip.mkv"
            self.assertTrue(out.exists())
            self.assertFalse(mp4.exists())
            p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                "-show_entries", "stream=codec_name",
                                "-of", "default=nw=1:nk=1", str(out)],
                               capture_output=True, text=True)
            self.assertEqual(p.stdout.strip(), "hevc")

            log2 = make_log(root, "mkv2")
            stats2 = mkv.run(work, Options(no_size_check=True), log2)
            log2.close()
            self.assertEqual(stats2.fail, 0)
            self.assertEqual(stats2.skip, 1)
            self.assertTrue(out.exists())


if __name__ == "__main__":
    unittest.main()
