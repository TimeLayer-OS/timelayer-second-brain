"""One project and one versioned action journal per Store database."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from time import sleep
from uuid import UUID, uuid4

from app.store import Store


def _open_store(path):
    # Concurrent first opens can race on Store's PRAGMA journal_mode=WAL,
    # which can return SQLITE_BUSY without waiting for the busy timeout.
    for delay in (0.01, 0.05, 0.2):
        try:
            return Store(path)
        except sqlite3.OperationalError as error:
            if str(error) != "database is locked":
                raise
            sleep(delay)
    return Store(path)


def _check(condition):
    if not condition:
        raise ValueError("Inconsistent journal data")


def _event_id(value):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9._-]{1,96}", value):
        raise ValueError("Invalid event id")
    return value


def _event(value):
    if type(value) is not dict:
        raise ValueError("Expected an event object")
    event = value.copy()
    limits = {"id": 96, "agent": 96, "action": 240, "outcome": 9, "detail": 4000}
    if (any(type(key) is not str for key in event) or event.keys() != limits.keys()
            or any(type(text) is not str for text in event.values())):
        raise ValueError("Invalid event fields")
    _event_id(event["id"])
    if event["outcome"] not in ("done", "failed", "unknown", "cancelled"):
        raise ValueError("Invalid outcome")
    for key, text in event.items():
        if len(text) > limits[key] or (key != "detail" and not text.strip()):
            raise ValueError("Invalid " + key + " length")
        if key == "detail":
            text = text.replace("\n", "").replace("\t", "")
        if re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", text):
            raise ValueError("Invalid character in " + key)
    return event


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _page(page_id, version, event, now):
    return dict(id=page_id, version=version, title="Action journal", body=_canonical(event),
                updated_at=now, source_refs=[], review_note="", reviewed_at=None,
                status="unreviewed", stale_sources=[], receipt_status="not_requested")


def _record(scope, page, event, request_id, previous):
    return _canonical(dict(brain_id=scope["brain_id"], project_id=scope["project_id"],
                           project_version=scope["project_version"], event=event,
                           request_id=request_id, page_id=page["id"], version=page["version"],
                           body_sha256=_digest(page["body"]), updated_at=page["updated_at"],
                           previous=previous))


def _state_digest(action_hex, status, proof):
    digest = sha256(f"{action_hex}:{status}:".encode())
    if proof is not None:
        digest.update(proof)
    return digest.hexdigest()


def _validated_row(scope, entry, agent, stored, version, previous):
    _check(entry["version"] == stored["version"] == version)
    event = _event(json.loads(entry["record"])["event"])
    _check(event["id"] == entry["event_id"])
    request_id = entry["request_id"]
    _check(str(UUID(request_id, version=4)) == request_id)
    page_id = scope["page_id"]
    page = _page(page_id, version, event, agent["created_at"])
    _check(stored["data"] == json.dumps(page, ensure_ascii=False, sort_keys=True))
    record = _record(scope, page, event, request_id, previous)
    action_hex = _digest(record)
    _check(entry["record"] == record and entry["action_hex"] == action_hex)
    _check(agent["id"] == action_hex and agent["entity_id"] == page_id
           and agent["title"] == event["action"])
    status, proof = entry["status"], entry["proof"]
    if status == "verified":
        _check(type(proof) is bytes and proof)
    else:
        _check(status in ("local", "pending") and proof is None)
    _check(entry["state_digest"] == _state_digest(action_hex, status, proof))
    return dict(event=event, page_id=page_id, version=version, request_id=request_id,
                action_hex=action_hex, status=status, record=record, proof=proof)


def _validate_response(response, request_id, action_hex):
    _check(type(response) is dict and type(response.get("status")) is str)
    unknown = response["status"] == "unknown"
    for key, expected in (("request_id", request_id), ("action_hex", action_hex)):
        if unknown and key not in response:
            continue
        _check(type(response.get(key)) is str and response[key] == expected)
    if not unknown:
        _check(type(response.get("http")) is int and response["http"] == 200
               and response["status"] == "confirmed")
    return response["status"]


class Journal:
    """Bind the first action to a dedicated page. Its versions hold successive events."""

    def __init__(self, path: Path):
        self._store = _open_store(path)
        with self._store._connection(write=True) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS journal_scope (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    brain_id TEXT NOT NULL, project_id TEXT NOT NULL,
                    project_version INTEGER NOT NULL, page_id TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS journal (
                    version INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL,
                    request_id TEXT UNIQUE NOT NULL, record TEXT NOT NULL,
                    action_hex TEXT UNIQUE NOT NULL, status TEXT NOT NULL,
                    proof BLOB, state_digest TEXT NOT NULL
                )
            """)
            self._load(db)

    def _project(self, db):
        projects = db.execute("""
            SELECT entity_id, current_version FROM entities WHERE kind='project'
        """).fetchall()
        histories = db.execute("""
            SELECT entity_id, count(*), max(version) FROM versions
            WHERE kind='project' GROUP BY entity_id
        """).fetchall()
        if not projects and not histories:
            return None
        _check(len(projects) == len(histories) == 1)
        project_id, version = projects[0]
        _check(type(version) is int and version >= 1)
        _check(tuple(histories[0]) == (project_id, version, version))
        project = self._store._get(db, "project", project_id, version)
        _check(project["id"] == project_id and type(project["version"]) is int)
        self._store._project_pages(db, project["page_ids"])
        return project

    def _bind(self, db, project, page_id, now):
        if project is None:
            project = dict(id=uuid4().hex, version=1, title="Second brain",
                           objective="", next_action="", page_ids=[])
        else:
            project = dict(project, version=project["version"] + 1)
        ids = self._store._project_pages(db, project["page_ids"] + [page_id])
        project.update(page_ids=ids, updated_at=now)
        self._store._save(db, "project", project, "created" if project["version"] == 1 else "updated")
        db.execute("INSERT INTO journal_scope VALUES (1, ?, ?, ?, ?)",
                   (uuid4().hex, project["id"], project["version"], page_id))
        return db.execute("SELECT * FROM journal_scope").fetchone()

    def _load(self, db):
        project = self._project(db)
        scope = db.execute("SELECT * FROM journal_scope").fetchall()
        entries = db.execute("SELECT * FROM journal ORDER BY version").fetchall()
        agents = db.execute("""
            SELECT id, entity_id, title, created_at FROM events
            WHERE kind='agent.recorded' ORDER BY sequence
        """).fetchall()
        _check(len(entries) == len(agents))
        if not scope:
            _check(not entries)
            return project, None, {}
        _check(len(scope) == 1 and entries and project is not None)
        scope = scope[0]
        page_id = scope["page_id"]
        _check(scope["project_id"] == project["id"] and page_id in project["page_ids"])
        linked = db.execute("""
            SELECT data FROM versions WHERE kind='project' AND entity_id=? AND version=?
        """, (project["id"], scope["project_version"])).fetchone()
        _check(linked and 1 <= scope["project_version"] <= project["version"])
        original = json.loads(linked[0])
        _check(original["id"] == project["id"] and original["version"] == scope["project_version"]
               and type(original["page_ids"]) is list and page_id in original["page_ids"])
        head = db.execute("""
            SELECT current_version FROM entities WHERE kind='page' AND entity_id=?
        """, (page_id,)).fetchone()
        _check(head and head[0] == len(entries))
        pages = db.execute("""
            SELECT version, data FROM versions WHERE kind='page' AND entity_id=? ORDER BY version
        """, (page_id,)).fetchall()
        _check(len(pages) == len(entries))

        rows = {}
        previous = None
        for version, (entry, agent, stored) in enumerate(zip(entries, agents, pages), 1):
            row = _validated_row(scope, entry, agent, stored, version, previous)
            _check(entry["event_id"] not in rows)
            rows[entry["event_id"]] = row
            previous = row["action_hex"]
        return project, scope, rows

    def rows(self) -> list[dict]:
        with self._store._connection() as db:
            return list(self._load(db)[2].values())

    def get(self, event_id: str) -> dict:
        with self._store._connection() as db:
            return self._load(db)[2][_event_id(event_id)]

    def record(self, event: dict) -> dict:
        event = _event(event)
        with self._store._connection(write=True) as db:
            project, scope, rows = self._load(db)
            if event["id"] in rows:
                row = rows[event["id"]]
                if row["event"] != event:
                    raise ValueError("Conflicting event id")
                return row

            now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
            page_id = scope["page_id"] if scope else uuid4().hex
            version = len(rows) + 1
            page = _page(page_id, version, event, now)
            self._store._save(db, "page", page, "created" if version == 1 else "updated")
            if not scope:
                scope = self._bind(db, project, page_id, now)
            previous = next(reversed(rows.values()))["action_hex"] if rows else None
            request_id = str(uuid4())
            record = _record(scope, page, event, request_id, previous)
            action_hex = _digest(record)
            db.execute("""
                INSERT INTO events(id, kind, entity_id, title, created_at)
                VALUES (?, 'agent.recorded', ?, ?, ?)
            """, (action_hex, page_id, event["action"], now))
            db.execute("INSERT INTO journal VALUES (?, ?, ?, ?, ?, 'local', NULL, ?)",
                       (version, event["id"], request_id, record, action_hex,
                        _state_digest(action_hex, "local", None)))
            return self._load(db)[2][event["id"]]

    def _transition(self, db, row, status, proof=None):
        changed = db.execute("""
            UPDATE journal SET status=?, proof=?, state_digest=?
            WHERE request_id=? AND action_hex=? AND status=?
        """, (status, proof, _state_digest(row["action_hex"], status, proof),
              row["request_id"], row["action_hex"], row["status"]))
        _check(changed.rowcount == 1)
        return self._load(db)[2][row["event"]["id"]]

    def sync(self, event_id: str, transport, verifier) -> dict:
        """Reserve once and trust the external verifier to validate the ZIP."""
        event_id = _event_id(event_id)
        with self._store._connection(write=True) as db:
            row = self._load(db)[2][event_id]
            if row["status"] == "verified":
                return row
            mode = "get"
            if row["status"] == "local":
                row = self._transition(db, row, "pending")
                mode = "issue"

        # Commit the reservation before either callback can run.
        request_id, action_hex = row["request_id"], row["action_hex"]
        response = transport(mode, request_id, action_hex)
        status = _validate_response(response, request_id, action_hex)
        if mode == "get" and status == "unknown":
            response = transport("reconcile", request_id, action_hex)
            status = _validate_response(response, request_id, action_hex)
        _check(status == "confirmed")
        proof = verifier(response, action_hex)
        if type(proof) is not bytes or not proof:
            raise ValueError("Expected nonempty verified proof bytes")

        with self._store._connection(write=True) as db:
            current = self._load(db)[2][event_id]
            _check(current["record"] == row["record"])
            if current["status"] == "verified":
                return current
            _check(current["status"] == "pending")
            return self._transition(db, current, "verified", proof)
