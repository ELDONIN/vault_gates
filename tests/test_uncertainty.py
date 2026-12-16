import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from vault_gates import layout, uncertainty
from vault_gates.cli import cli_main
from vault_gates.models import Options

from tests.helpers import make_log


class TestUncertainty(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.work = self.root / "work"
        self.work.mkdir()

    def _run(self, fn, opts=None, name="u"):
        log = make_log(self.root, name)
        try:
            return fn(self.work, opts or Options(), log)
        finally:
            log.close()

    def test_add_marks_canonical_and_generic(self):
        files = {
            "2024-01-02_03.04.05.jpeg": b"a",
            "2024-01-02_03.04.05.123_001.jpeg": b"b",
            "photo.jpg": b"c",
        }
        for name, data in files.items():
            (self.work / name).write_bytes(data)

        stats = self._run(uncertainty.run_add)

        self.assertEqual((stats.ok, stats.skip, stats.fail), (3, 0, 0))
        expected = {
            "2024-01-02_03.04.05~.jpeg": b"a",
            "2024-01-02_03.04.05.123~_001.jpeg": b"b",
            "photo~.jpg": b"c",
        }
        for name, data in expected.items():
            self.assertTrue((self.work / name).exists(), name)
            self.assertEqual((self.work / name).read_bytes(), data)
        for name in files:
            self.assertFalse((self.work / name).exists(), name)
        records = [json.loads(line) for line in
                   (self.root / "logs" / "u.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["action"] for r in records], ["renamed"] * 3)

    def test_add_skips_marked_non_media_and_protected(self):
        names = (
            "2024-01-02_03.04.05~.jpeg",
            "~photo.jpg",
            "photo~.jpg",
            "ns_protect.jpg",
            "notes.txt",
        )
        for name in names:
            (self.work / name).write_bytes(b"x")

        stats = self._run(uncertainty.run_add)

        self.assertEqual((stats.ok, stats.skip, stats.fail), (0, 4, 0))
        for name in names:
            self.assertTrue((self.work / name).exists(), name)
        self.assertFalse((self.work / "notes~.txt").exists())

    def test_add_prefix_position(self):
        (self.work / "2024-01-02_03.04.05_001.jpeg").write_bytes(b"a")
        (self.work / "photo.jpg").write_bytes(b"b")

        stats = self._run(uncertainty.run_add, Options(mark_position="prefix"))

        self.assertEqual((stats.ok, stats.skip, stats.fail), (2, 0, 0))
        self.assertTrue((self.work / "~2024-01-02_03.04.05_001.jpeg").exists())
        self.assertTrue((self.work / "~photo.jpg").exists())

    def test_remove_strips_marks(self):
        marked = {
            "~2024-01-02_03.04.05.jpeg": "2024-01-02_03.04.05.jpeg",
            "2024-01-02_03.04.06.123~_001.jpeg": "2024-01-02_03.04.06.123_001.jpeg",
            "photo~.jpg": "photo.jpg",
            "~photo2.png": "photo2.png",
        }
        for name in marked:
            (self.work / name).write_bytes(b"x")
        (self.work / "2024-01-02_03.04.07.jpeg").write_bytes(b"y")
        (self.work / "other.jpg").write_bytes(b"z")

        stats = self._run(uncertainty.run_remove)

        self.assertEqual((stats.ok, stats.skip, stats.fail), (4, 2, 0))
        for old, new in marked.items():
            self.assertFalse((self.work / old).exists(), old)
            self.assertTrue((self.work / new).exists(), new)
        self.assertTrue((self.work / "2024-01-02_03.04.07.jpeg").exists())
        self.assertTrue((self.work / "other.jpg").exists())

    def test_add_collision_skipped(self):
        (self.work / "photo.jpg").write_bytes(b"new")
        (self.work / "photo~.jpg").write_bytes(b"old")

        stats = self._run(uncertainty.run_add)

        self.assertEqual((stats.ok, stats.skip, stats.fail), (0, 2, 0))
        self.assertEqual((self.work / "photo.jpg").read_bytes(), b"new")
        self.assertEqual((self.work / "photo~.jpg").read_bytes(), b"old")

    def test_remove_collision_skipped(self):
        (self.work / "~photo.jpg").write_bytes(b"new")
        (self.work / "photo.jpg").write_bytes(b"old")

        stats = self._run(uncertainty.run_remove)

        self.assertEqual((stats.ok, stats.skip, stats.fail), (0, 2, 0))
        self.assertEqual((self.work / "~photo.jpg").read_bytes(), b"new")
        self.assertEqual((self.work / "photo.jpg").read_bytes(), b"old")

    def test_dry_run_makes_no_changes(self):
        (self.work / "photo.jpg").write_bytes(b"a")
        stats_add = self._run(uncertainty.run_add, Options(dry_run=True), name="u_add")
        self.assertEqual((stats_add.ok, stats_add.skip, stats_add.fail), (1, 0, 0))
        self.assertTrue((self.work / "photo.jpg").exists())
        self.assertFalse((self.work / "photo~.jpg").exists())

        (self.work / "photo2~.jpg").write_bytes(b"b")
        stats_remove = self._run(uncertainty.run_remove, Options(dry_run=True),
                                 name="u_remove")
        self.assertEqual((stats_remove.ok, stats_remove.skip, stats_remove.fail),
                         (1, 1, 0))
        self.assertTrue((self.work / "photo2~.jpg").exists())
        self.assertFalse((self.work / "photo2.jpg").exists())

    def test_nested_and_service_dirs(self):
        sub = self.work / "sub"
        sub.mkdir()
        (sub / "a.jpg").write_bytes(b"x")
        for service in ("!00_ignore", "ignore", ".hidden"):
            d = self.work / service
            d.mkdir()
            (d / "b.jpg").write_bytes(b"x")

        stats = self._run(uncertainty.run_add)

        self.assertEqual((stats.ok, stats.skip, stats.fail), (1, 0, 0))
        self.assertTrue((sub / "a~.jpg").exists())
        for service in ("!00_ignore", "ignore", ".hidden"):
            self.assertTrue((self.work / service / "b.jpg").exists(), service)
            self.assertFalse((self.work / service / "b~.jpg").exists(), service)

    def test_add_then_remove_roundtrip(self):
        original = "2024-01-02_03.04.05.123_001.jpeg"
        (self.work / original).write_bytes(b"x")
        (self.work / "photo.jpg").write_bytes(b"y")

        self._run(uncertainty.run_add, name="u1")
        self.assertTrue((self.work / "2024-01-02_03.04.05.123~_001.jpeg").exists())
        self.assertTrue((self.work / "photo~.jpg").exists())

        self._run(uncertainty.run_remove, name="u2")
        self.assertTrue((self.work / original).exists())
        self.assertTrue((self.work / "photo.jpg").exists())


class TestUncertaintyCli(unittest.TestCase):
    def test_cli_add_and_remove_pipelines(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            add_dir = root / layout.FOLDER_RENAME_ADD
            add_dir.mkdir(parents=True)
            (add_dir / "photo.jpg").write_bytes(b"x")

            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                rc = cli_main(root, ["--no-color", "rename_add"])
            self.assertEqual(rc, 0)
            self.assertTrue((add_dir / "photo~.jpg").exists())
            logs = list((root / layout.FOLDER_LOGS).glob("rename_add_~_*.log"))
            manifests = list((root / layout.FOLDER_LOGS).glob("rename_add_~_*.jsonl"))
            self.assertTrue(logs)
            self.assertTrue(manifests)

            remove_dir = root / layout.FOLDER_RENAME_REMOVE
            (add_dir / "photo~.jpg").rename(remove_dir / "photo~.jpg")
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                rc = cli_main(root, ["--no-color", "rename_remove"])
            self.assertEqual(rc, 0)
            self.assertTrue((remove_dir / "photo.jpg").exists())
            self.assertFalse((remove_dir / "photo~.jpg").exists())
            self.assertTrue(list((root / layout.FOLDER_LOGS).glob("rename_remove_~_*.log")))

    def test_cli_physical_folder_name(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / layout.FOLDER_RENAME_ADD
            work.mkdir(parents=True)
            (work / "photo.jpg").write_bytes(b"x")
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                rc = cli_main(root, ["--no-color", layout.FOLDER_RENAME_ADD])
            self.assertEqual(rc, 0)
            self.assertTrue((work / "photo~.jpg").exists())


if __name__ == "__main__":
    unittest.main()
