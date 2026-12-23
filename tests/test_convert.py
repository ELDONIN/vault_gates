import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vault_gates import context, fsutil, hdr, tools
from vault_gates.convert import jxl, mkv, opus, webp
from vault_gates.models import Options

from tests.helpers import make_apng, make_audio, make_image, make_log, make_video, run_cmd, which


def probe_codec(path: Path, stream: str) -> str:
    import subprocess
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", stream,
         "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True)
    return res.stdout.strip()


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
        stats = self._run(Options(jxl_lossy=False))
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
        stats = self._run(Options(keep_source=True, jxl_lossy=True, quality=80))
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

    def test_overwrite_replaces_target(self):
        jpg = self.work / "d.jpg"
        make_image(jpg)
        target = self.work / "d.jxl"
        target.write_bytes(b"old")
        stats = self._run(Options(overwrite=True, jxl_lossy=False))
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertFalse(jpg.exists())
        self.assertGreater(target.stat().st_size, 3)

    def test_apng_is_encoded_as_animation(self):
        png = self.work / "anim.png"
        make_apng(png)
        self.assertTrue(fsutil.is_animated_png(png))
        stats = self._run(Options(jxl_lossy=False))
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        out = self.work / "anim.jxl"
        self.assertTrue(out.exists())
        self.assertFalse(png.exists())
        probe = probe_codec(out, "v:0")
        self.assertEqual(probe, "jpegxl_anim")

    def test_lossy_distance_option(self):
        jpg = self.work / "e.jpg"
        make_image(jpg)
        stats = self._run(Options(jxl_lossy=True, distance=1.0, no_size_check=True))
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue((self.work / "e.jxl").exists())

    def test_no_lossless_jpeg_reencodes_pixels(self):
        jpg = self.work / "f.jpg"
        make_image(jpg)
        stats = self._run(Options(jxl_lossy=False, no_lossless_jpeg=True))
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue((self.work / "f.jxl").exists())
        self.assertFalse(jpg.exists())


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

    def test_same_stem_sources_do_not_overwrite_each_other(self):
        jpg = self.work / "a.jpg"
        png = self.work / "a.png"
        make_image(jpg)
        make_image(png)
        stats = self._run(Options(jobs=4))
        self.assertEqual((stats.ok, stats.skip, stats.fail), (1, 1, 0))
        self.assertTrue((self.work / "a.webp").exists())
        leftovers = [p.name for p in (jpg, png) if p.exists()]
        self.assertEqual(len(leftovers), 1, leftovers)
        self.assertEqual(sorted(p.name for p in self.work.iterdir()),
                         sorted(["a.webp", *leftovers]))

    def test_lossless_level_option(self):
        png = self.work / "z.png"
        make_image(png)
        stats = self._run(Options(webp_z=4))
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue((self.work / "z.webp").exists())

    def test_lossy_method_and_keep_source(self):
        png = self.work / "m.png"
        make_image(png)
        stats = self._run(Options(webp_lossy=True, quality=75, webp_method=2,
                                  keep_source=True, no_size_check=True))
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue(png.exists())
        self.assertTrue((self.work / "m.webp").exists())


class TestJxlCommand(unittest.TestCase):
    """Аргументы cjxl по умолчанию и с явными опциями (без запуска утилит)."""

    def test_default_is_lossy_d1(self):
        cmd = jxl._build_cmd(Path("a.jpg"), Path("a.jxl"), Options())
        self.assertEqual(cmd, ["cjxl", "--lossless_jpeg=0", "-d", "1", "-e", "7",
                               "a.jpg", "a.jxl"])

    def test_default_png_has_no_lossless_jpeg_flag(self):
        cmd = jxl._build_cmd(Path("a.png"), Path("a.jxl"), Options())
        self.assertEqual(cmd, ["cjxl", "-d", "1", "-e", "7", "a.png", "a.jxl"])

    def test_explicit_distance(self):
        cmd = jxl._build_cmd(Path("a.jpg"), Path("a.jxl"), Options(distance=2.0))
        self.assertEqual(cmd, ["cjxl", "--lossless_jpeg=0", "-d", "2", "-e", "7",
                               "a.jpg", "a.jxl"])

    def test_explicit_quality(self):
        cmd = jxl._build_cmd(Path("a.png"), Path("a.jxl"), Options(quality=80))
        self.assertEqual(cmd, ["cjxl", "-q", "80", "-e", "7", "a.png", "a.jxl"])

    def test_distance_has_priority_over_quality(self):
        cmd = jxl._build_cmd(Path("a.png"), Path("a.jxl"),
                             Options(distance=1.5, quality=80))
        self.assertIn("-d", cmd)
        self.assertIn("1.5", cmd)
        self.assertNotIn("-q", cmd)

    def test_lossless_jpeg_transcode_command(self):
        cmd = jxl._build_cmd(Path("a.jpg"), Path("a.jxl"), Options(jxl_lossy=False))
        self.assertEqual(cmd, ["cjxl", "--lossless_jpeg=1", "-q", "100",
                               "a.jpg", "a.jxl"])

    def test_lossless_pixels_command(self):
        cmd = jxl._build_cmd(Path("a.png"), Path("a.jxl"), Options(jxl_lossy=False))
        self.assertEqual(cmd, ["cjxl", "-d", "0", "-e", "7", "a.png", "a.jxl"])

    def test_lossless_jpeg_pixels_command(self):
        cmd = jxl._build_cmd(Path("a.jpg"), Path("a.jxl"),
                             Options(jxl_lossy=False, no_lossless_jpeg=True))
        self.assertEqual(cmd, ["cjxl", "--lossless_jpeg=0", "-d", "0", "-e", "7",
                               "a.jpg", "a.jxl"])


class TestWebpCommand(unittest.TestCase):
    """Аргументы cwebp по умолчанию (lossless) и в lossy-режиме."""

    def test_default_is_lossless(self):
        cmd = webp._build_cmd(Path("a.png"), Path("a.webp"), Options())
        self.assertEqual(cmd, ["cwebp", "-lossless", "-z", "6",
                               "-metadata", "all", "a.png", "-o", "a.webp"])

    def test_lossy_default_quality(self):
        cmd = webp._build_cmd(Path("a.png"), Path("a.webp"), Options(webp_lossy=True))
        self.assertEqual(cmd, ["cwebp", "-q", "90", "-m", "4",
                               "-metadata", "all", "a.png", "-o", "a.webp"])

    def test_lossy_explicit_quality_and_method(self):
        cmd = webp._build_cmd(Path("a.png"), Path("a.webp"),
                              Options(webp_lossy=True, quality=75, webp_method=2))
        self.assertEqual(cmd, ["cwebp", "-q", "75", "-m", "2",
                               "-metadata", "all", "a.png", "-o", "a.webp"])


class TestMkvProbeUnits(unittest.TestCase):
    """Разбор ffprobe-проб и решения о skip/субтитрах (без внешних утилит)."""

    def test_already_target_requires_hevc_and_opus(self):
        self.assertTrue(mkv._already_target({"video": ["hevc"], "audio": ["opus"]}))
        self.assertFalse(mkv._already_target({"video": ["hevc"], "audio": ["aac"]}))
        # аудио уже Opus, но видео не HEVC — файл нужно перекодировать
        self.assertFalse(mkv._already_target({"video": ["h264"], "audio": ["opus"]}))
        self.assertFalse(mkv._already_target({}))

    def test_subs_copy_ok(self):
        self.assertTrue(mkv._subs_copy_ok({}))
        self.assertTrue(mkv._subs_copy_ok({"subtitle": ["subrip", "ass"]}))
        self.assertFalse(mkv._subs_copy_ok({"subtitle": ["subrip", "mov_text"]}))
        self.assertFalse(mkv._subs_copy_ok({"subtitle": ["tx3g"]}))

    def test_probe_streams_parses_ffprobe_json(self):
        payload = json.dumps({"streams": [
            {"codec_type": "video", "codec_name": "hevc"},
            {"codec_type": "audio", "codec_name": "opus"},
            {"codec_type": "subtitle", "codec_name": "mov_text"},
            {"codec_type": "data", "codec_name": "bin_data"},
        ]})
        res = tools.ToolResult(rc=0, stdout=payload, stderr="", sec=0.0,
                               cmd=["ffprobe"])
        with mock.patch.object(mkv.tools, "run_tool", return_value=res):
            probe = mkv._probe_streams(Path("a.mkv"), None)
        self.assertEqual(probe, {"video": ["hevc"], "audio": ["opus"],
                                 "subtitle": ["mov_text"]})

    def test_probe_streams_returns_empty_on_failure(self):
        res = tools.ToolResult(rc=1, stdout="", stderr="err", sec=0.0,
                               cmd=["ffprobe"])
        with mock.patch.object(mkv.tools, "run_tool", return_value=res):
            self.assertEqual(mkv._probe_streams(Path("a.mkv"), None), {})


class TestStagesWithMocks(unittest.TestCase):
    """Оркестрация этапов с замоканными утилитами (без внешних бинарников)."""

    def setUp(self):
        self._prev_ctx = context.install(context.RunContext())
        self.addCleanup(context.install, self._prev_ctx)
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.work = self.root / "work"
        self.work.mkdir()
        self.log = make_log(self.root, "mock_stage")
        self.addCleanup(self.log.close)

    def _fake_tool(self, payload: bytes = b"x" * 4, rc: int = 0):
        calls: list[list[str]] = []

        def fake_run(cmd, log=None, timeout=None):
            calls.append([str(c) for c in cmd])
            if rc == 0:
                Path(str(cmd[-1])).write_bytes(payload)
            return tools.ToolResult(rc=rc, stdout="", stderr="boom" if rc else "",
                                    sec=0.0, cmd=[str(c) for c in cmd])

        return calls, fake_run

    def test_opus_run_ok(self):
        wav = self.work / "a.wav"
        wav.write_bytes(b"0" * 100)
        calls, fake = self._fake_tool(b"opus")
        with mock.patch.object(tools, "require_tools"), \
                mock.patch.object(tools, "run_tool", side_effect=fake):
            stats = opus.run(self.work, Options(jobs=1), self.log)
        self.assertEqual((stats.ok, stats.fail, stats.deleted), (1, 0, 1))
        self.assertEqual(calls[0][0], "ffmpeg")
        self.assertTrue((self.work / "a.opus").exists())
        self.assertFalse(wav.exists())

    def test_opus_run_failure_keeps_source(self):
        wav = self.work / "a.wav"
        wav.write_bytes(b"0" * 100)
        _, fake = self._fake_tool(rc=1)
        with mock.patch.object(tools, "require_tools"), \
                mock.patch.object(tools, "run_tool", side_effect=fake):
            stats = opus.run(self.work, Options(jobs=1), self.log)
        self.assertEqual((stats.ok, stats.fail), (0, 1))
        self.assertTrue(wav.exists())
        self.assertEqual([p.name for p in self.work.iterdir()], ["a.wav"])

    def test_jxl_run_with_mocked_cjxl(self):
        jpg = self.work / "a.jpg"
        jpg.write_bytes(b"jpeg-bytes")
        calls, fake = self._fake_tool(b"jx")
        with mock.patch.object(hdr, "classify_batch", return_value={}), \
                mock.patch.object(tools, "require_tools"), \
                mock.patch.object(tools, "run_tool", side_effect=fake):
            stats = jxl.run(self.work, Options(jobs=1), self.log)
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertEqual(calls[0][0], "cjxl")
        self.assertEqual((self.work / "a.jxl").read_bytes(), b"jx")
        self.assertFalse(jpg.exists())

    def test_webp_run_with_mocked_cwebp(self):
        png = self.work / "a.png"
        png.write_bytes(b"png-bytes")
        calls, fake = self._fake_tool(b"webp")
        with mock.patch.object(hdr, "classify_batch", return_value={}), \
                mock.patch.object(tools, "require_tools"), \
                mock.patch.object(tools, "run_tool", side_effect=fake):
            stats = webp.run(self.work, Options(jobs=1), self.log)
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertEqual(calls[0][0], "cwebp")
        self.assertEqual((self.work / "a.webp").read_bytes(), b"webp")
        self.assertFalse(png.exists())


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
            self.assertEqual(stats.deleted, 1)
            self.assertEqual(stats.trashed, 0)
            self.assertTrue((work / "a.opus").exists())
            self.assertFalse(wav.exists())

    def test_trash_stats(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_jxl_opus_mkv"
            work.mkdir()
            wav = work / "a.wav"
            make_audio(wav)
            trash = root / "trash"
            log = make_log(root, "opus_trash")
            stats = opus.run(work, Options(trash_dir=trash), log)
            log.close()
            self.assertEqual((stats.ok, stats.fail), (1, 0))
            self.assertEqual((stats.deleted, stats.trashed), (0, 1))
            self.assertTrue((trash / "a.wav").exists())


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

    def test_inplace_mkv_reencoded_when_audio_not_opus(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_jxl_opus_mkv"
            work.mkdir()
            mkv_file = work / "clip.mkv"
            run_cmd(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                     "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=0.4",
                     "-f", "lavfi", "-i", "sine=frequency=440:duration=0.4",
                     "-shortest", "-c:v", "mpeg4", "-c:a", "aac", str(mkv_file)])
            log = make_log(root, "mkv_inplace")
            stats = mkv.run(work, Options(no_size_check=True), log)
            log.close()
            self.assertEqual((stats.ok, stats.fail), (1, 0))
            self.assertTrue(mkv_file.exists())
            self.assertEqual(sorted(p.name for p in work.iterdir()), ["clip.mkv"])
            self.assertEqual(probe_codec(mkv_file, "v:0"), "hevc")
            self.assertEqual(probe_codec(mkv_file, "a:0"), "opus")

            log2 = make_log(root, "mkv_inplace2")
            stats2 = mkv.run(work, Options(no_size_check=True), log2)
            log2.close()
            self.assertEqual((stats2.ok, stats2.skip, stats2.fail), (0, 1, 0))

    def test_mov_text_subtitles_fallback_to_srt(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "rename_jxl_opus_mkv"
            work.mkdir()
            srt = work / "subs.srt"
            srt.write_text("1\n00:00:00,000 --> 00:00:00,300\nhello\n", encoding="utf-8")
            mp4 = work / "clip.mp4"
            run_cmd(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                     "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=0.4",
                     "-f", "lavfi", "-i", "sine=frequency=440:duration=0.4",
                     "-i", str(srt), "-shortest",
                     "-c:v", "mpeg4", "-c:a", "aac", "-c:s", "mov_text", str(mp4)])
            srt.unlink()
            log = make_log(root, "mkv_subs")
            stats = mkv.run(work, Options(no_size_check=True), log)
            log.close()
            self.assertEqual((stats.ok, stats.fail), (1, 0))
            out = work / "clip.mkv"
            self.assertTrue(out.exists())
            self.assertFalse(mp4.exists())
            self.assertEqual(probe_codec(out, "s:0"), "subrip")
            log_text = (root / "logs" / "mkv_subs.log").read_text(encoding="utf-8")
            self.assertIn("перекодирование в SRT", log_text)


if __name__ == "__main__":
    unittest.main()
