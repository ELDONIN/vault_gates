import unittest

from vault_gates import layout


class TestLayout(unittest.TestCase):
    def test_numbered_folder_order(self):
        self.assertEqual(list(layout.NUMBERED_DIRS), sorted(layout.NUMBERED_DIRS))
        self.assertEqual(layout.NUMBERED_DIRS[0], "!00_ignore")
        self.assertEqual(layout.NUMBERED_DIRS[-1], "!99_logs")

    def test_pipeline_dirs(self):
        self.assertEqual(layout.PIPELINE_DIRS["rename"], "!03_rename")
        self.assertEqual(layout.PIPELINE_DIRS["rename_jxl_opus_mkv"],
                         "!01_rename_jxl_opus_mkv")
        self.assertEqual(layout.PIPELINE_DIRS["rename_webp_opus_mkv"],
                         "!02_rename_webp_opus_mkv")
        self.assertEqual(layout.PIPELINE_DIRS["photos_to_PDF"], "!04_photos_to_PDF")
        self.assertEqual(layout.PIPELINE_DIRS["jpeg_sort"], "!05_jpeg_sort")
        self.assertEqual(layout.PIPELINE_DIRS["rename_add_~"], "!06_rename_add_~")
        self.assertEqual(layout.PIPELINE_DIRS["rename_remove_~"], "!07_rename_remove_~")
        self.assertEqual(len(set(layout.PIPELINE_DIRS.values())),
                         len(layout.PIPELINE_DIRS))
        self.assertEqual(layout.JPEG_SORT_BUCKETS,
                         ("with_exif", "without_exif", "not_jxl"))

    def test_resolve_pipeline_aliases(self):
        self.assertEqual(layout.resolve_pipeline("rename_jxl_opus_mkv"),
                         "rename_jxl_opus_mkv")
        self.assertEqual(layout.resolve_pipeline("rename_jxl"), "rename_jxl_opus_mkv")
        self.assertEqual(layout.resolve_pipeline("rename_webp"), "rename_webp_opus_mkv")
        self.assertEqual(layout.resolve_pipeline("!02_rename_webp_opus_mkv"),
                         "rename_webp_opus_mkv")
        self.assertEqual(layout.resolve_pipeline("photos_to_pdf"), "photos_to_PDF")
        self.assertEqual(layout.resolve_pipeline("jpeg"), "jpeg_sort")
        self.assertEqual(layout.resolve_pipeline("jpegsort"), "jpeg_sort")
        self.assertEqual(layout.resolve_pipeline("!05_jpeg_sort"), "jpeg_sort")
        self.assertEqual(layout.resolve_pipeline("rename_add"), "rename_add_~")
        self.assertEqual(layout.resolve_pipeline("!06_rename_add_~"), "rename_add_~")
        self.assertEqual(layout.resolve_pipeline("rename_remove"), "rename_remove_~")
        self.assertEqual(layout.resolve_pipeline("!07_rename_remove_~"),
                         "rename_remove_~")
        self.assertIsNone(layout.resolve_pipeline("bogus"))

    def test_skip_dirs(self):
        for name in ("ignore", "logs", "trash", "!00_ignore", "!99_logs", "!98_trash",
                     "!00 ignore", ".git", ".hidden"):
            self.assertTrue(layout.is_skip_dir(name), name)
        for name in ("rename", "!03_rename", "album", "!01_rename_jxl_opus_mkv",
                     "!05_jpeg_sort", "!06_rename_add_~"):
            self.assertFalse(layout.is_skip_dir(name), name)

    def test_strip_number_prefix(self):
        self.assertEqual(layout.strip_number_prefix("!00_ignore"), "ignore")
        self.assertEqual(layout.strip_number_prefix("!99_logs"), "logs")
        self.assertEqual(layout.strip_number_prefix("album"), "album")


if __name__ == "__main__":
    unittest.main()
