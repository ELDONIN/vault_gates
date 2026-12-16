import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
