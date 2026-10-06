"""不依赖模型或数据库的用户场景规则测试；所有文件只在临时目录生成。"""
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.pdf_organizer_service import PdfOrganizerService


class PdfOrganizerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.service = PdfOrganizerService("test-not-a-real-key")

    def preview(self, **options):
        return self.service.preview("task-test", 1, {"root_path": str(self.root), "date_source": "filename", **options})

    def test_missing_date_clarifies_and_scan_does_not_move(self):
        (self.root / "report-2026-09.pdf").write_bytes(b"%PDF-1.4 controlled")
        result = self.preview(date_source=None)
        self.assertEqual("needs_clarification", result["status"])
        result = self.preview()
        self.assertEqual("ready", result["status"])
        self.assertEqual("2026-09/report-2026-09.pdf", result["proposal"]["intent"]["moves"][0]["destination"])
        self.assertFalse((self.root / "2026-09").exists())
        self.service.recheck(self.service.verify(result["ticket"]))

    def test_skips_conflicts_unknown_dates_and_non_recursive(self):
        for name in ("2026-09-a.pdf", "unknown.pdf", "2026-08-good.pdf", "notes.txt"):
            (self.root / name).write_bytes(b"test")
        (self.root / "2026-09").mkdir()
        (self.root / "2026-09/2026-09-a.pdf").write_bytes(b"do-not-overwrite")
        result = self.preview()
        self.assertEqual((1, 2), (result["planned"], result["skipped"]))
        self.assertEqual(3, len(result["proposal"]["organizer_metadata"]["rows"]))
        self.assertEqual("blocked", self.preview(conflict_policy="stop")["status"])
        self.assertEqual("blocked", self.preview(missing_policy="stop")["status"])

    def test_tamper_changed_file_and_empty(self):
        self.assertEqual("nothing_to_do", self.preview()["status"])
        path = self.root / "20260901.pdf"
        path.write_bytes(b"old")
        result = self.preview()
        with self.assertRaises(ValueError):
            self.service.verify(result["ticket"] + "0")
        path.write_bytes(b"new contents")
        with self.assertRaises(ValueError):
            self.service.recheck(result["proposal"])

    def test_modified_time_and_ambiguous_filename(self):
        self.assertIsNone(self.service.month_from_name("2026-08-to-2026-09.pdf"))
        self.assertEqual("2026-09", self.service.month_from_name("2026年9月报告.pdf"))
        (self.root / "no-date.pdf").write_bytes(b"test")
        self.assertEqual("ready", self.preview(date_source="modified_time")["status"])

    def test_link_is_not_followed(self):
        target = self.root / "target.txt"
        target.write_bytes(b"private")
        try:
            (self.root / "2026-09.pdf").symlink_to(target)
        except OSError:
            self.skipTest("Windows link creation not permitted")
        result = self.preview()
        self.assertEqual(0, result["planned"])
