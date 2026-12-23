import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from organize_downloads import build_plan, category_for, main  # noqa: E402


class DownloadOrganizerTests(unittest.TestCase):
    def test_category_is_case_insensitive_and_unknown_goes_to_other(self):
        self.assertEqual(category_for(Path("report.PDF")), "PDFs")
        self.assertEqual(category_for(Path("notes.txt")), "Documents")
        self.assertEqual(category_for(Path("README")), "Other")

    def test_preview_does_not_move_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "invoice.pdf").write_text("x", encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(root)]), 0)
            self.assertTrue((root / "invoice.pdf").exists())
            self.assertFalse((root / "PDFs").exists())

    def test_apply_moves_files_and_ignores_directories(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "photo.JPG").write_text("x", encoding="utf-8")
            (root / "readme.md").write_text("x", encoding="utf-8")
            (root / "already-a-folder").mkdir()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(root), "--apply"]), 0)
            self.assertTrue((root / "Images" / "photo.JPG").is_file())
            self.assertTrue((root / "Documents" / "readme.md").is_file())
            self.assertTrue((root / "already-a-folder").is_dir())

    def test_apply_never_overwrites_existing_target(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "notes.txt").write_text("new", encoding="utf-8")
            old = root / "Documents" / "notes.txt"
            old.parent.mkdir()
            old.write_text("old", encoding="utf-8")
            moves, skipped = build_plan(root)
            self.assertEqual(moves, [])
            self.assertEqual(len(skipped), 1)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(root), "--apply"]), 0)
            self.assertEqual(old.read_text(encoding="utf-8"), "old")
            self.assertTrue((root / "notes.txt").exists())


if __name__ == "__main__":
    unittest.main()
