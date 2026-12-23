import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from vault_gates import fsutil


class TestTrash(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.trash = self.root / "trash"
        self.trash.mkdir()

    def test_move_to_trash_and_collision(self):
        src1 = self.root / "a.jpg"
        src1.write_bytes(b"one")
        dst1 = fsutil.move_to_trash(src1, self.trash)
        self.assertFalse(src1.exists())
        self.assertEqual(dst1, self.trash / "a.jpg")
        self.assertEqual(dst1.read_bytes(), b"one")

        src2 = self.root / "a.jpg"
        src2.write_bytes(b"two")
        dst2 = fsutil.move_to_trash(src2, self.trash)
        self.assertEqual(dst2, self.trash / "a_1.jpg")
        self.assertEqual(dst2.read_bytes(), b"two")

    def test_trash_target_reserves_unique_names(self):
        src = self.root / "a.jpg"
        src.write_bytes(b"x")
        first = fsutil.trash_target(src, self.trash)
        second = fsutil.trash_target(src, self.trash)
        self.assertEqual((first.name, second.name), ("a.jpg", "a_1.jpg"))
        self.assertTrue(first.is_file())
        self.assertTrue(second.is_file())

    def test_move_to_trash_parallel_same_names(self):
        sources = []
        for i in range(8):
            directory = self.root / f"d{i}"
            directory.mkdir()
            path = directory / "a.jpg"
            path.write_bytes(f"payload-{i}".encode())
            sources.append(path)
        results: list[Path] = []
        errors: list[Exception] = []
        lock = threading.Lock()

        def worker(path: Path) -> None:
            try:
                moved = fsutil.move_to_trash(path, self.trash)
            except Exception as exc:  # pragma: no cover - диагностика теста
                with lock:
                    errors.append(exc)
                return
            with lock:
                results.append(moved)

        threads = [threading.Thread(target=worker, args=(p,)) for p in sources]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(len({p.name for p in results}), len(sources))
        self.assertEqual({p.read_bytes() for p in results},
                         {f"payload-{i}".encode() for i in range(len(sources))})
        for path in sources:
            self.assertFalse(path.exists())

    def test_move_to_trash_failure_removes_placeholder(self):
        src = self.root / "a.jpg"
        src.write_bytes(b"data")
        with mock.patch.object(fsutil.os, "replace", side_effect=OSError("replace")), \
                mock.patch.object(fsutil.shutil, "move", side_effect=OSError("move")):
            with self.assertRaises(OSError):
                fsutil.move_to_trash(src, self.trash)
        self.assertEqual(list(self.trash.iterdir()), [])
        self.assertEqual(src.read_bytes(), b"data")

    def test_remove_or_trash(self):
        p1 = self.root / "keep.png"
        p1.write_bytes(b"x")
        trashed = fsutil.remove_or_trash(p1, self.trash)
        self.assertEqual(trashed, self.trash / "keep.png")
        self.assertTrue(trashed.exists())
        self.assertFalse(p1.exists())

        p2 = self.root / "gone.png"
        p2.write_bytes(b"y")
        self.assertIsNone(fsutil.remove_or_trash(p2, None))
        self.assertFalse(p2.exists())

    def test_trash_dir_is_skipped_by_iter_files(self):
        (self.trash / "IMG_20240102_030405.jpg").write_bytes(b"x")
        self.assertEqual(fsutil.iter_files(self.root), [])

    def test_numbered_service_dirs_are_skipped_by_iter_files(self):
        for name in ("!00_ignore", "!99_logs", "!98_trash"):
            d = self.root / name
            d.mkdir()
            (d / "IMG_20240102_030405.jpg").write_bytes(b"x")
        work = self.root / "work"
        work.mkdir()
        (work / "a.jpg").write_bytes(b"x")
        self.assertEqual(fsutil.iter_files(self.root), [work / "a.jpg"])


if __name__ == "__main__":
    unittest.main()
