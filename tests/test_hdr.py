"""Тесты HDR: детект, маскирование ISO-блока, HDR-JXL, тонмаппинг для WebP/PDF."""

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vault_gates import context, hdr, layout, photos_to_pdf, tools
from vault_gates.cli import cli_main
from vault_gates.convert import jxl, webp
from vault_gates.errors import ToolMissingError
from vault_gates.models import Options

from tests.helpers import (make_hdr_jxl, make_image, make_log, make_ultra_hdr,
                           run_cmd, which)


def _out(cmd) -> str:
    res = subprocess.run([str(c) for c in cmd], capture_output=True, text=True)
    if res.returncode != 0:
        raise AssertionError(f"command failed: {cmd}\n{res.stderr}")
    return res.stdout


def _uhdr_ready() -> bool:
    return bool(which("magick") and which("ultrahdr_app") and hdr.uhdr_supported())


class TestHdrDetect(unittest.TestCase):
    """Определение типа файла (exiftool + jxlinfo)."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    @unittest.skipUnless(which("exiftool") and which("ffmpeg"), "нужны exiftool и ffmpeg")
    def test_sdr_jpeg(self):
        jpg = self.root / "plain.jpg"
        make_image(jpg)
        info = hdr.classify_batch([jpg])[str(jpg)]
        self.assertEqual(info.kind, hdr.KIND_SDR)
        self.assertFalse(info.is_hdr)

    @unittest.skipUnless(which("exiftool") and which("magick"), "нужны exiftool и magick")
    def test_16bit_png_is_high_depth(self):
        png = self.root / "p16.png"
        run_cmd(["magick", "-size", "8x8", "gradient:", "-depth", "16", str(png)])
        info = hdr.classify_batch([png])[str(png)]
        self.assertEqual(info.kind, hdr.KIND_HIGH_DEPTH)
        self.assertFalse(info.is_hdr)

    @unittest.skipUnless(which("exiftool") and which("ultrahdr_app") and which("magick"),
                         "нужны exiftool, ultrahdr_app, magick")
    def test_ultra_hdr_jpeg(self):
        jpg = self.root / "uhdr.jpg"
        make_ultra_hdr(jpg)
        info = hdr.classify_batch([jpg])[str(jpg)]
        self.assertEqual(info.kind, hdr.KIND_ULTRA_HDR)
        self.assertTrue(info.is_hdr)

    @unittest.skipUnless(which("jxlinfo") and which("cjxl") and which("magick"),
                         "нужны jxlinfo, cjxl, magick")
    def test_hdr_jxl(self):
        path = self.root / "hdr.jxl"
        make_hdr_jxl(path)
        info = hdr.classify_jxl(path)
        self.assertEqual((info.kind, info.transfer), (hdr.KIND_HDR, "pq"))

    @unittest.skipUnless(which("jxlinfo") and which("ffmpeg") and which("cjxl"),
                         "нужны jxlinfo, ffmpeg, cjxl")
    def test_sdr_jxl(self):
        png = self.root / "sdr.png"
        make_image(png)
        path = self.root / "sdr.jxl"
        run_cmd(["cjxl", "-d", "1", "-e", "1", str(png), str(path)])
        info = hdr.classify_jxl(path)
        self.assertEqual(info.kind, hdr.KIND_SDR)
        self.assertFalse(info.is_hdr)


class TestClassifyCache(unittest.TestCase):
    """Кэш классификации HDR в контексте запуска (pre-flight + этап)."""

    def setUp(self):
        self._prev = context.install(context.RunContext())
        self.addCleanup(context.install, self._prev)
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.jpg = self.root / "a.jpg"
        self.jpg.write_bytes(b"jpeg-bytes")
        self.calls: list[list[str]] = []

    def _fake_run(self, cmd, log=None, timeout=None):
        self.calls.append([str(c) for c in cmd])
        payload = json.dumps([{"SourceFile": str(self.jpg)}])
        return tools.ToolResult(rc=0, stdout=payload, stderr="", sec=0.0,
                                cmd=[str(c) for c in cmd])

    def _patched(self):
        return mock.patch.multiple(
            tools, which=mock.Mock(return_value="/usr/bin/exiftool"),
            run_tool=mock.Mock(side_effect=self._fake_run))

    def test_second_call_uses_cache(self):
        with self._patched():
            first = hdr.classify_batch([self.jpg])
            second = hdr.classify_batch([self.jpg])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(first, second)
        self.assertEqual(first[str(self.jpg)].kind, hdr.KIND_SDR)

    def test_changed_file_is_reclassified(self):
        with self._patched():
            hdr.classify_batch([self.jpg])
            self.jpg.write_bytes(b"jpeg-bytes-changed")
            hdr.classify_batch([self.jpg])
        self.assertEqual(len(self.calls), 2)

    def test_new_run_context_rechecks(self):
        with self._patched():
            hdr.classify_batch([self.jpg])
            previous = context.install(context.RunContext())
            try:
                hdr.classify_batch([self.jpg])
            finally:
                context.install(previous)
        self.assertEqual(len(self.calls), 2)


class TestMaskIsoGainmap(unittest.TestCase):
    """Маскирование APP2-блоков ISO/IEC 21496-1 (без внешних утилит)."""

    def test_masks_app2_marker(self):
        payload = b"urn:iso:std:iso:ts:21496:-1\x00\x00\x02" + b"\x00" * 8
        segment = b"\xff\xe2" + (len(payload) + 2).to_bytes(2, "big") + payload
        data = b"\xff\xd8" + segment + b"tail"
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "a.jpg"
            dst = Path(td) / "b.jpg"
            src.write_bytes(data)
            self.assertEqual(hdr.mask_iso_gainmap(src, dst), 1)
            out = dst.read_bytes()
            self.assertEqual(len(out), len(data))
            self.assertEqual(out[3], 0xEF)  # APP2 -> APP15
            self.assertEqual(src.read_bytes(), data)
            self.assertEqual(hdr.mask_iso_gainmap(dst, dst.with_name("c.jpg")), 0)

    def test_ignores_non_app2(self):
        data = b"\xff\xd8\xff\xeb\x00\x20" + b"urn:iso:std:iso:ts:21496:-1\x00"
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "a.jpg"
            dst = Path(td) / "b.jpg"
            src.write_bytes(data)
            self.assertEqual(hdr.mask_iso_gainmap(src, dst), 0)
            self.assertFalse(dst.exists())


class TestHdrCommands(unittest.TestCase):
    """Аргументы утилит для HDR-веток (без запуска утилит)."""

    def test_uhdr_pq_cmd(self):
        cmd = hdr._uhdr_pq_cmd(Path("a.jpg"), Path("t.png"))
        self.assertEqual(cmd[0], "magick")
        self.assertIn("uhdr:output-color-transfer=pq", cmd)
        self.assertIn("UHDR:a.jpg", cmd)
        self.assertIn("profile:skip=HDRGM,ICC", cmd)

    def test_tonemap_filter(self):
        vf = hdr._tonemap_filter("pq")
        self.assertIn("tin=smpte2084", vf)
        self.assertIn(f"npl={hdr.DEFAULT_TONEMAP_NITS}", vf)
        self.assertIn("tonemap=hable", vf)
        self.assertIn("tin=arib-std-b67", hdr._tonemap_filter("hlg"))

    def test_jxl_hdr_cmd(self):
        cmd = jxl._build_hdr_cmd(Path("t.png"), Path("t.jxl"), Options())
        self.assertEqual(cmd, ["cjxl", "--override_bitdepth=10", "-d", "1", "-e", "7",
                               "-x", "color_space=Rec2100PQ", "t.png", "t.jxl"])

    def test_jxl_cmd_color_space_suffix(self):
        cmd = jxl._build_cmd(Path("a.png"), Path("a.jxl"), Options(), "Rec2100HLG")
        self.assertEqual(cmd[-4:], ["-x", "color_space=Rec2100HLG", "a.png", "a.jxl"])

    def test_webp_metadata_without_xmp(self):
        cmd = webp._build_cmd(Path("a.png"), Path("a.webp"), Options(),
                              metadata="icc,exif")
        self.assertIn("icc,exif", cmd)
        self.assertNotIn("all", cmd)


class TestHdrCapabilities(unittest.TestCase):
    """Кэш поддержки Ultra HDR, pre-flight проверки возможностей (без утилит)."""

    def test_uhdr_support_cache_is_per_context(self):
        previous = context.install(context.RunContext())
        self.addCleanup(context.install, previous)
        with mock.patch.object(hdr.tools, "which", return_value=None):
            self.assertFalse(hdr.uhdr_supported())
        # тот же контекст — значение берётся из кэша, а не перепроверяется
        with mock.patch.object(hdr.tools, "which", return_value="/usr/bin/magick"), \
                mock.patch.object(hdr.tools, "run_tool",
                                  return_value=tools.ToolResult(
                                      rc=0, stdout="  UHDR  rw", stderr="",
                                      sec=0.0, cmd=["magick", "-list", "format"])):
            self.assertFalse(hdr.uhdr_supported())
            context.install(context.RunContext())
            self.assertTrue(hdr.uhdr_supported())

    def test_jxl_required_tools_include_uhdr_capability(self):
        path = Path("a.jpg")
        infos = {str(path): hdr.HdrInfo(hdr.KIND_ULTRA_HDR, "Ultra HDR")}
        with mock.patch.object(hdr, "classify_batch", return_value=infos):
            need = jxl.required_tools(Path("."), Options(), files=[path])
        self.assertEqual(need, {"cjxl", "magick", hdr.UHDR_CAPABILITY})

    def test_webp_required_tools_include_hdr_tools(self):
        path = Path("a.jpg")
        infos = {str(path): hdr.HdrInfo(hdr.KIND_ULTRA_HDR, "Ultra HDR")}
        with mock.patch.object(hdr, "classify_batch", return_value=infos):
            need = webp.required_tools(Path("."), Options(), files=[path])
        self.assertIn("cwebp", need)
        self.assertIn("magick", need)
        self.assertIn(hdr.UHDR_CAPABILITY, need)

    def test_pdf_required_tools_include_hdr_tools(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "pdf"
            work.mkdir()
            photo = work / "a.jpg"
            photo.write_bytes(b"x")
            infos = {str(photo): hdr.HdrInfo(hdr.KIND_ULTRA_HDR, "Ultra HDR")}
            with mock.patch.object(hdr, "classify_batch", return_value=infos):
                need = photos_to_pdf.required_tools(work, Options())
        self.assertIn("magick", need)
        self.assertIn("ffmpeg", need)
        self.assertIn(hdr.UHDR_CAPABILITY, need)

    def test_cli_preflight_reports_missing_uhdr_before_rename(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.PIPELINE_DIRS["rename_jxl_opus_mkv"]
            work.mkdir(parents=True)
            (work / "a.jpg").write_bytes(b"x")
            out, err = io.StringIO(), io.StringIO()

            def fake_classify(paths, log=None):
                return {str(p): hdr.HdrInfo(hdr.KIND_ULTRA_HDR, "Ultra HDR")
                        for p in paths}

            with mock.patch.object(hdr, "classify_batch", side_effect=fake_classify), \
                    mock.patch.object(hdr, "require_uhdr_support",
                                      side_effect=ToolMissingError("нужен libultrahdr")), \
                    mock.patch.object(tools, "which", return_value="/usr/bin/x"), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli_main(root, ["--no-color", "rename_jxl_opus_mkv"])
            self.assertEqual(rc, 2)
            self.assertIn("libultrahdr", err.getvalue())
            # pre-flight сработал до начала работы: файл и лог пайплайна не тронуты
            self.assertEqual((work / "a.jpg").read_bytes(), b"x")
            self.assertFalse(
                (root / layout.FOLDER_LOGS / "rename_jxl_opus_mkv.log").exists())


@unittest.skipUnless(_uhdr_ready() and which("cjxl") and which("djxl") and which("exiftool"),
                     "нужны magick с UHDR (libultrahdr), cjxl, djxl, exiftool")
class TestJxlHdr(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.work = self.root / "rename_jxl_opus_mkv"
        self.work.mkdir()

    def tearDown(self):
        self._td.cleanup()

    def _run(self, opts=None):
        log = make_log(self.root, "jxl_hdr")
        stats = jxl.run(self.work, opts or Options(jobs=1), log)
        log.close()
        return stats

    def test_ultra_hdr_to_hdr_jxl(self):
        jpg = self.work / "a.jpg"
        make_ultra_hdr(jpg)
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        out = self.work / "a.jxl"
        self.assertTrue(out.exists())
        self.assertFalse(jpg.exists())
        info = _out(["jxlinfo", str(out)])
        self.assertIn("10-bit", info)
        self.assertIn("Transfer function: PQ", info)
        self.assertIn("Primaries: Rec.2100", info)

    def test_ultra_hdr_lossless_jpeg_transcode_roundtrip(self):
        jpg = self.work / "b.jpg"
        make_ultra_hdr(jpg)
        original = jpg.read_bytes()
        stats = self._run(Options(jxl_lossy=False, jobs=1))
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        restored = self.root / "restored.jpg"
        run_cmd(["djxl", "-J", str(self.work / "b.jxl"), str(restored)])
        self.assertEqual(restored.read_bytes(), original)

    def test_missing_uhdr_support_raises(self):
        jpg = self.work / "c.jpg"
        make_ultra_hdr(jpg)
        log = make_log(self.root, "jxl_hdr_nosupport")
        with mock.patch.object(hdr, "uhdr_supported", return_value=False):
            with self.assertRaises(ToolMissingError):
                jxl.run(self.work, Options(jobs=1), log)
        log.close()
        self.assertTrue(jpg.exists())


@unittest.skipUnless(_uhdr_ready() and which("cwebp") and which("dwebp")
                     and which("ffmpeg") and which("exiftool") and which("cjxl"),
                     "нужны magick с UHDR (libultrahdr), cwebp, ffmpeg, exiftool, cjxl")
class TestWebpHdr(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.work = self.root / "rename_webp_opus_mkv"
        self.work.mkdir()

    def tearDown(self):
        self._td.cleanup()

    def _run(self, opts=None):
        log = make_log(self.root, "webp_hdr")
        stats = webp.run(self.work, opts or Options(jobs=1), log)
        log.close()
        return stats

    def _log_text(self) -> str:
        return (self.root / "logs" / "webp_hdr.log").read_text(encoding="utf-8")

    def test_ultra_hdr_tonemapped_with_warning(self):
        jpg = self.work / "a.jpg"
        make_ultra_hdr(jpg)
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        out = self.work / "a.webp"
        self.assertTrue(out.exists())
        self.assertFalse(jpg.exists())
        self.assertIn("HDR → SDR (тонмаппинг)", self._log_text())
        self.assertNotIn(b"hdrgm", out.read_bytes())

    def test_hdr_jxl_tonemapped_with_djxl(self):
        path = self.work / "h.jxl"
        make_hdr_jxl(path)
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertTrue((self.work / "h.webp").exists())
        text = self._log_text()
        self.assertIn("HDR → SDR (тонмаппинг)", text)
        self.assertIn(f"--display_nits={hdr.DEFAULT_TONEMAP_NITS}", text)

    def test_sdr_has_no_hdr_warning(self):
        png = self.work / "s.png"
        make_image(png)
        stats = self._run()
        self.assertEqual((stats.ok, stats.fail), (1, 0))
        self.assertNotIn("HDR → SDR", self._log_text())


@unittest.skipUnless(_uhdr_ready() and which("ffmpeg") and which("exiftool"),
                     "нужны magick с UHDR (libultrahdr), ffmpeg, exiftool")
class TestPdfHdr(unittest.TestCase):
    def test_ultra_hdr_tonemapped_with_warning(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "photos_to_PDF"
            work.mkdir()
            make_ultra_hdr(work / "a.jpg")
            log = make_log(root, "pdf_hdr")
            stats = photos_to_pdf.run(work, Options(jobs=1), log)
            log.close()
            self.assertEqual((stats.ok, stats.fail), (1, 0))
            self.assertTrue((work / "a.pdf").exists())
            text = (root / "logs" / "pdf_hdr.log").read_text(encoding="utf-8")
            self.assertIn("HDR → SDR (тонмаппинг)", text)


@unittest.skipUnless(_uhdr_ready() and which("exiftool") and which("cjxl"),
                     "нужны magick с UHDR (libultrahdr), exiftool, cjxl")
class TestCliHdrSupport(unittest.TestCase):
    def test_cli_reports_missing_uhdr_support(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "!01_rename_jxl_opus_mkv"
            work.mkdir()
            make_ultra_hdr(work / "a.jpg")
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(hdr, "uhdr_supported", return_value=False), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli_main(root, ["--dry-run", "--no-color", "rename_jxl_opus_mkv"])
            self.assertEqual(rc, 2)
            self.assertIn("libultrahdr", err.getvalue())
