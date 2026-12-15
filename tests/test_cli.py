import tempfile
import unittest
from pathlib import Path

from vault_gates.cli import cli_main, PIPELINE_ORDER

from tests.helpers import make_image, which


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


if __name__ == "__main__":
    unittest.main()
