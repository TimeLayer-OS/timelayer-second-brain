from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app.journal import Journal
from app.pages import history, save_page
from app.store import ConflictError, Store


def event(key):
    return dict(id=key, agent="test", action="check", outcome="done", detail="")


class Pages(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "brain.db"
        self.journal = Journal(self.path)
        self.store = Store(self.path)

    def test_readback_and_repeat(self):
        first = save_page(self.journal, "  Café ", "one\n")
        key = first["id"]
        self.assertEqual(first, dict(id=key, version=1, title="Café", body="one\n"))
        row = self.journal.record(event("first"))
        second = save_page(self.journal, "Edit", "", key, 1)
        self.assertEqual(second, dict(id=key, version=2, title="Edit", body=""))
        other = save_page(self.journal, "Other", "two")
        reopened = Journal(self.path)
        last = reopened.record(event("last"))
        self.assertEqual(reopened.record(event("first")), row)
        self.assertEqual(reopened.rows(), [row, last])
        self.assertEqual(last["page_id"], row["page_id"])
        self.assertEqual(history(reopened, key), [first, second])
        state = Store(self.path).state()
        project, = state["projects"]
        self.assertEqual(project["page_ids"], [key, row["page_id"], other["id"]])
        self.assertEqual(project["version"], 3)
        self.assertEqual([p["body"] for p in self.store.history("page", key)], ["one\n", ""])

    def test_preserve_sources_and_project(self):
        source = self.store.create_source("Source", "v1")["id"]
        original = self.store.create_page("Page", "Draft", [source])
        key = original["id"]
        project = self.store.create_project("Work", "Goal", "Next", [key])
        reviewed = self.store.review_page(key, 1, {source: 1}, "Checked")
        self.store.update_source(source, 1, "Source", "v2")
        save_page(self.journal, "Extra", "")
        edit = save_page(self.journal, "Page", "New", key, 2)
        old, review, current = self.store.history("page", key)
        self.assertEqual((old, review), (original, reviewed))
        self.assertEqual(current["source_refs"], original["source_refs"])
        self.assertEqual(current["status"], "needs_recheck")
        self.assertIsNone(current["reviewed_at"])
        self.assertEqual(current["review_note"], "")
        self.assertEqual(current["receipt_status"], "not_requested")
        self.assertEqual(history(self.journal, key)[2], edit)
        state = self.store.state()
        self.assertIn(current, state["pages"])
        for field in ("id", "title", "objective", "next_action"):
            self.assertEqual(state["projects"][0][field], project[field])

    def test_rejections_are_atomic(self):
        agent = self.journal.record(event("a"))["page_id"]
        detached = self.store.create_page("Loose", "", [])["id"]
        key = save_page(self.journal, "Page", "")["id"]
        before = self.store.export()
        for invalid in (agent, detached, "missing", "", False, []):
            with self.assertRaises(ValueError):
                history(self.journal, invalid)
            with self.assertRaises(ValueError):
                save_page(self.journal, "Bad", "", invalid, 1)
        for version in (None, True, 1.0, 0, "1"):
            with self.assertRaises(ValueError):
                save_page(self.journal, "Bad", "", key, version)
        with self.assertRaises(ValueError):
            save_page(self.journal, "Bad", "", expected_version=1)
        for title, body in ((" ", ""), ("a" * 201, ""), ("ok", "b" * 200001), ("ok", None)):
            with self.assertRaises(ValueError):
                save_page(self.journal, title, body)
        after = self.store.export()
        after["exported_at"] = before["exported_at"]
        self.assertEqual(before, after)

    def test_conflict(self):
        page = save_page(self.journal, "One", "")
        key = page["id"]
        current = save_page(Journal(self.path), "Two", "", key, 1)
        with self.assertRaises(ConflictError):
            save_page(self.journal, "Lost", "", key, 1)
        self.assertEqual(history(self.journal, key), [page, current])

    def test_attachment_rollback(self):
        with patch.object(Store, "_project_pages", side_effect=ValueError):
            with self.assertRaises(ValueError):
                save_page(self.journal, "One", "")
        self.assertFalse(any(self.store.state().values()))
        self.assertFalse(self.store.export()["versions"])

    def test_inconsistent_head(self):
        key = save_page(self.journal, "One", "")["id"]
        save_page(self.journal, "Two", "", key, 1)
        with self.store._connection(write=True) as db:
            db.execute("UPDATE entities SET current_version=1 WHERE kind='page' AND entity_id=?",
                       (key,))
        with self.assertRaises(ValueError):
            history(self.journal, key)
        with self.assertRaises(ValueError):
            save_page(self.journal, "Three", "", key, 1)

    def test_page_limit(self):
        for _ in range(99):
            page = save_page(self.journal, "Note", "")
        with self.assertRaises(ValueError):
            save_page(self.journal, "Overflow", "")
        self.journal.record(event("a"))
        with self.assertRaises(ValueError):
            save_page(self.journal, "Overflow", "")
        save_page(self.journal, "Edit", "", page["id"], 1)
        self.journal.record(event("b"))
        self.assertEqual(len(self.store.state()["pages"]), 100)
        self.assertEqual(len(Journal(self.path).rows()), 2)


if __name__ == "__main__":
    unittest.main()
