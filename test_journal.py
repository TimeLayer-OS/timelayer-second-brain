"""Synthetic journal tests. Run with python3 -IB test_journal.py."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Barrier, Event
import unittest
from uuid import UUID

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.journal import Journal
from app.store import Store


def action(event_id="one", **changes):
    event = dict(id=event_id, agent="Tester", action="Check sample", outcome="done", detail="")
    event.update(changes)
    return event


def confirm(mode, request_id, action_hex):
    return dict(http=200, status="confirmed", request_id=request_id, action_hex=action_hex)


def verify(response, action_hex):
    if response["action_hex"] != action_hex:
        raise ValueError("Wrong digest")
    return b"synthetic verifier output"


class JournalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "knowledge.sqlite3"

    def test_isolation_and_chain(self):
        first = Journal(self.path)
        other = Journal(self.path.parent / "other" / self.path.name)
        self.assertEqual(first.rows(), [])
        event = action(detail="雪\n\tΩ")
        row = first.record(event)
        self.assertEqual(set(row), {"event", "page_id", "version", "request_id",
                                    "action_hex", "status", "record", "proof"})
        self.assertEqual(row["status"], "local")
        self.assertIsNone(row["proof"])
        self.assertEqual(UUID(row["request_id"]).version, 4)
        self.assertEqual(other.rows(), [])
        independent = other.record(event)
        self.assertNotEqual(row["action_hex"], independent["action_hex"])
        record = json.loads(row["record"])
        self.assertNotEqual(record["brain_id"], json.loads(independent["record"])["brain_id"])
        self.assertEqual(record["event"], event)
        self.assertEqual(row["record"], json.dumps(record, sort_keys=True, ensure_ascii=False,
                                                  separators=(",", ":")))
        self.assertEqual(row["action_hex"], sha256(row["record"].encode()).hexdigest())
        second = Journal(self.path).record(action("two"))
        linked = json.loads(second["record"])
        self.assertEqual(linked["brain_id"], record["brain_id"])
        self.assertEqual(linked["previous"], row["action_hex"])
        self.assertEqual(first.rows(), [row, second])
        state = Store(self.path).state()
        self.assertEqual(state["projects"][0]["page_ids"], [row["page_id"]])
        self.assertEqual([e["kind"] for e in state["events"]].count("agent.recorded"), 2)
        for version, item in enumerate(first.rows(), 1):
            self.assertEqual((item["page_id"], item["version"]), (row["page_id"], version))
            page = Store(self.path).history("page", row["page_id"])[version - 1]
            self.assertEqual(json.loads(page["body"]), item["event"])
            self.assertEqual(json.loads(item["record"])["body_sha256"],
                             sha256(page["body"].encode()).hexdigest())

    def test_existing_store(self):
        store = Store(self.path)
        page = store.create_page("Action journal", "Keep this", [])
        store.update_page(page["id"], 1, "Notes", "Keep both", [])
        project = store.create_project("Research", "Read", "Write", [page["id"]])
        project = store.update_project(project["id"], 1, "Research", "Read", "Edit", [page["id"]])
        before = store.export()["versions"]
        journal = Journal(self.path)
        row = journal.record(action())
        journal.record(action("two"))
        self.assertEqual(journal.record(action()), row)
        with self.assertRaises(ValueError):
            journal.record(action(detail="changed"))
        current, = store.state()["projects"]
        self.assertEqual(current, dict(project, version=3, updated_at=current["updated_at"],
                                       page_ids=[page["id"], row["page_id"]]))
        self.assertEqual([v for v in store.export()["versions"] if v in before], before)
        self.assertEqual(len(store.history("page", row["page_id"])), 2)
        store.update_project(current["id"], 3, "New title", "", "", current["page_ids"])
        self.assertEqual(journal.get("one"), row)
        store.update_project(current["id"], 4, "New title", "", "", [page["id"]])
        with self.assertRaises(ValueError):
            journal.rows()

    def test_ambiguous_projects(self):
        store = Store(self.path)
        for name in ("A", "B"):
            store.create_project(name, "", "", [])
        before = store.export()["versions"]
        with self.assertRaises(ValueError):
            Journal(self.path).record(action())
        self.assertEqual(before, store.export()["versions"])

    def test_validation(self):
        journal = Journal(self.path)
        for invalid in [None, [], {}, dict(action(), extra=""), action(id="x/y"),
                        action(id="é"), action(id=""), action(id="a"*97), action(id="a\n"),
                        action(agent=""), action(agent=" "*4), action(agent="a"*97),
                        action(action="a"*241), action(action=""), action(outcome="DONE"),
                        action(detail=False), action(detail="a"*4001), action(detail="\r"),
                        action(detail="\u0085"), action(detail="\ud800"), action(agent="a\t"),
                        action(action="a\n"), action(detail="\x00"), action(action="\x7f")]:
            with self.subTest(invalid=str(invalid)[:100]), self.assertRaises(ValueError):
                journal.record(invalid)
        self.assertEqual(Store(self.path).state()["events"], [])
        with self.assertRaises(KeyError):
            journal.get("missing")
        for outcome in ("done", "failed", "unknown", "cancelled"):
            event = action(outcome.ljust(96, "-"), agent="a"*96, action="a"*240,
                           detail="a"*4000, outcome=outcome)
            self.assertEqual(journal.record(event)["event"], event)

    def test_atomic_rollback(self):
        journal = Journal(self.path)
        with journal._store._connection(write=True) as db:
            db.execute("""CREATE TRIGGER stop BEFORE INSERT ON journal
                          BEGIN SELECT RAISE(ABORT, 'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            journal.record(action())
        self.assertEqual(journal.rows(), [])
        store = Store(self.path)
        self.assertEqual(store.export()["versions"], [])
        self.assertEqual(store.state()["events"], [])

    def test_lost_response_and_reconcile(self):
        journal = Journal(self.path)
        row = journal.record(action())
        calls = []

        def transport(mode, request_id, action_hex):
            calls.append(mode)
            self.assertEqual((request_id, action_hex), (row["request_id"], row["action_hex"]))
            self.assertEqual(journal.get("one")["status"], "pending")
            if mode == "issue":
                raise TimeoutError
            if mode == "get":
                return {"status": "unknown"}
            return confirm(mode, request_id, action_hex)

        def verifier(response, action_hex):
            journal.record(action("another"))
            return verify(response, action_hex)

        with self.assertRaises(TimeoutError):
            journal.sync("one", transport, verifier)
        fresh = Journal(self.path)
        self.assertEqual(fresh.get("one"), dict(row, status="pending"))
        result = fresh.sync("one", transport, verifier)
        self.assertEqual(result, dict(row, status="verified", proof=b"synthetic verifier output"))
        self.assertEqual(Journal(self.path).sync("one", None, None), result)
        self.assertEqual(calls, ["issue", "get", "reconcile"])

    def test_failed_checks_stay_pending(self):
        journal = Journal(self.path)
        row = journal.record(action())
        calls = []

        def reject(*args):
            self.fail("Unexpected callback")

        for changes in ({"http": 200.0}, {"http": 201}, {"status": "pending"},
                        {"request_id": "wrong"}, {"action_hex": "wrong"}):
            def transport(*args):
                calls.append(args[0])
                return dict(confirm(*args), **changes)

            with self.assertRaises(ValueError):
                journal.sync("one", transport, reject)
        self.assertEqual(calls, ["issue"] + ["get"] * 4)
        for bad in (None, b"", "proof", bytearray(b"proof")):
            with self.assertRaises(ValueError):
                journal.sync("one", confirm, lambda *_: bad)
        def failed_verifier(*args):
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            journal.sync("one", confirm, failed_verifier)
        self.assertEqual(journal.get("one"), dict(row, status="pending"))

    def test_parallel_record_and_sync(self):
        start = Barrier(4)
        issued, release = Event(), Event()
        modes = []

        def publish(_):
            start.wait(timeout=10)
            return Journal(self.path).record(action())

        def transport(mode, request_id, action_hex):
            modes.append(mode)
            if mode == "issue":
                issued.set()
                self.assertTrue(release.wait(10))
            return confirm(mode, request_id, action_hex)

        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(pool.map(publish, range(4)))
            journal = Journal(self.path)
            self.assertEqual(rows, [rows[0]] * 4)
            self.assertEqual(journal.rows(), [rows[0]])
            future = pool.submit(journal.sync, "one", transport, lambda *_: b"late proof")
            try:
                self.assertTrue(issued.wait(10))
                winner = Journal(self.path).sync("one", transport, verify)
            finally:
                release.set()
            self.assertEqual(future.result(timeout=10), winner)
        self.assertEqual(modes, ["issue", "get"])
        self.assertEqual(journal.get("one")["proof"], b"synthetic verifier output")

    def test_project_unlinked_during_verification(self):
        journal = Journal(self.path)
        journal.record(action())
        store = Store(self.path)
        project, = store.state()["projects"]

        def verify_and_unlink(response, action_hex):
            proof = verify(response, action_hex)
            store.update_project(project["id"], project["version"], "Edited", "", "", [])
            return proof

        with self.assertRaises(ValueError):
            journal.sync("one", confirm, verify_and_unlink)
        with store._connection() as db:
            row = db.execute("SELECT status, proof FROM journal").fetchone()
            self.assertEqual(tuple(row), ("pending", None))

    def test_unknown_only_reconciles_matching_pending_requests(self):
        journal = Journal(self.path)
        journal.record(action())
        modes = []

        def transport(mode, request_id, action_hex):
            modes.append(mode)
            if mode == "get":
                return {"status": "unknown", "request_id": "unrelated"}
            return {"status": "unknown"}

        for _ in range(2):
            with self.assertRaises(ValueError):
                journal.sync("one", transport, verify)
        self.assertEqual(modes, ["issue", "get"])
        self.assertEqual(journal.get("one")["status"], "pending")

    def test_corruption_blocks_all_operations(self):
        attacks = ("UPDATE journal SET record=record || ' ' WHERE version=1",
                    "UPDATE journal SET action_hex=zeroblob(32) WHERE version=2",
                    "UPDATE journal SET proof=x'01' WHERE version=1",
                    "UPDATE journal SET status='verified' WHERE version=2",
                    "UPDATE journal_scope SET brain_id='changed'",
                    "UPDATE entities SET current_version=1 WHERE kind='page'",
                    "DELETE FROM journal WHERE version=2")
        for index, sql in enumerate(attacks):
            with self.subTest(sql=sql):
                journal = Journal(self.path.parent / str(index) / self.path.name)
                journal.record(action())
                journal.record(action("two"))
                journal.sync("one", confirm, verify)
                with journal._store._connection(write=True) as db:
                    db.execute(sql)
                for operation in (journal.rows, lambda: journal.get("two"),
                                  lambda: journal.record(action("three")),
                                  lambda: journal.sync("two", None, None)):
                    with self.assertRaises(ValueError):
                        operation()

    def test_external_page_edit_blocks_sync(self):
        journal = Journal(self.path)
        row = journal.record(action())
        Store(self.path).update_page(row["page_id"], 1, "Action journal", "edited", [])
        with self.assertRaises(ValueError):
            journal.sync("one", None, None)


if __name__ == "__main__":
    unittest.main()
