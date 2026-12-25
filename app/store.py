"""Versioned local library, wiki and projects; no network or model execution.

Every write publishes an immutable version and its event in one transaction.
Page status describes a manual review and source-version freshness, never truth.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid


class ConflictError(ValueError):
    """The caller's entity or source versions are no longer current."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _text(value, field, limit, required=False):
    if not isinstance(value, str):
        raise ValueError(field + " must be text")
    if len(value) > limit:
        raise ValueError(field + " exceeds " + str(limit) + " characters")
    if required and not value.strip():
        raise ValueError(field + " is required")
    return value.strip() if field == "title" else value


def _ids(value, field):
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError(field + " must be a list of at most 100 ids")
    if any(not isinstance(item, str) or not item or len(item) > 100 for item in value):
        raise ValueError(field + " contains an invalid id")
    if len(value) != len(set(value)):
        raise ValueError(field + " contains duplicate ids")
    return list(value)


def _version(value):
    if type(value) is not int or value < 1:
        raise ValueError("expected_version must be a positive integer")
    return value


class Store:
    def __init__(self, db_path):
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._connection(transaction=False) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS entities (
                    kind TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    current_version INTEGER NOT NULL,
                    PRIMARY KEY (kind, entity_id)
                );
                CREATE TABLE IF NOT EXISTS versions (
                    kind TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    data TEXT NOT NULL,
                    PRIMARY KEY (kind, entity_id, version)
                );
                CREATE TABLE IF NOT EXISTS events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT NOT NULL UNIQUE,
                    kind TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS connections (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    name TEXT NOT NULL,
                    path TEXT NOT NULL UNIQUE,
                    active INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    root_dev INTEGER NOT NULL,
                    root_ino INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS source_origins (
                    connection_id TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    source_id TEXT NOT NULL UNIQUE,
                    last_imported_digest TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    availability TEXT NOT NULL,
                    PRIMARY KEY (connection_id, relative_path)
                );
                CREATE TRIGGER IF NOT EXISTS versions_no_update
                BEFORE UPDATE ON versions BEGIN
                    SELECT RAISE(ABORT, 'versions are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS versions_no_delete
                BEFORE DELETE ON versions BEGIN
                    SELECT RAISE(ABORT, 'versions are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS events_no_update
                BEFORE UPDATE ON events BEGIN
                    SELECT RAISE(ABORT, 'events are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS events_no_delete
                BEFORE DELETE ON events BEGIN
                    SELECT RAISE(ABORT, 'events are append-only');
                END;
            """)

    @contextmanager
    def _connection(self, write=False, transaction=True):
        connection = sqlite3.connect(str(self.db_path), timeout=15, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            # Readers also use one snapshot for entities, references and events.
            if transaction:
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _get(self, connection, kind, entity_id, expected_version=None):
        if not isinstance(entity_id, str) or not entity_id or len(entity_id) > 100:
            raise ValueError("invalid entity id")
        row = connection.execute("""
            SELECT v.data FROM entities e JOIN versions v
            ON v.kind=e.kind AND v.entity_id=e.entity_id
            AND v.version=e.current_version WHERE e.kind=? AND e.entity_id=?
        """, (kind, entity_id)).fetchone()
        if row is None:
            raise KeyError(entity_id)
        item = json.loads(row["data"])
        if expected_version is not None and item["version"] != _version(expected_version):
            raise ConflictError("This " + kind + " changed; reload before saving")
        return item

    def _save(self, connection, kind, item, action):
        connection.execute("INSERT INTO versions VALUES (?, ?, ?, ?)",
                           (kind, item["id"], item["version"],
                            json.dumps(item, ensure_ascii=False, sort_keys=True)))
        connection.execute("""
            INSERT INTO entities VALUES (?, ?, ?)
            ON CONFLICT(kind, entity_id) DO UPDATE SET current_version=excluded.current_version
        """, (kind, item["id"], item["version"]))
        connection.execute("""
            INSERT INTO events(id, kind, entity_id, title, created_at) VALUES (?, ?, ?, ?, ?)
        """, (uuid.uuid4().hex, kind + "." + action, item["id"],
              item["title"], item["updated_at"]))
        return item

    def _source_refs(self, connection, source_ids):
        return [{"id": source_id,
                 "version": self._get(connection, "source", source_id)["version"]}
                for source_id in _ids(source_ids, "source_ids")]

    def _page_status(self, page, sources):
        result = dict(page)
        stale = []
        for ref in page["source_refs"]:
            source = sources.get(ref["id"])
            current = source["version"] if source else None
            availability = (source or {}).get("origin", {}).get("availability", "available")
            if current != ref["version"] or availability != "available":
                stale.append({"id": ref["id"],
                              "title": source["title"] if source else ref["id"],
                              "version": ref["version"], "current_version": current,
                              "reason": availability if availability != "available" else "version_changed"})
        result["stale_sources"] = stale
        result["status"] = ("needs_recheck" if stale else
                            "reviewed" if page["reviewed_at"] else "unreviewed")
        return result

    def _current(self, connection, kind):
        rows = connection.execute("""
            SELECT v.data FROM entities e JOIN versions v
            ON v.kind=e.kind AND v.entity_id=e.entity_id
            AND v.version=e.current_version WHERE e.kind=?
        """, (kind,)).fetchall()
        items = [json.loads(row["data"]) for row in rows]
        if kind == "source":
            observations = {row["source_id"]: row for row in connection.execute(
                "SELECT source_id, observed_at, availability FROM source_origins").fetchall()}
            for item in items:
                observation = observations.get(item["id"])
                if observation is not None and "origin" in item:
                    item["origin"] = dict(item["origin"], observed_at=observation["observed_at"],
                                          availability=observation["availability"])
        return sorted(items, key=lambda item: (item["updated_at"], item["id"]), reverse=True)

    def _events(self, connection):
        rows = connection.execute("""
            SELECT id, kind, entity_id, title, created_at FROM events ORDER BY sequence DESC
        """).fetchall()
        return [dict(row) for row in rows]

    def _state(self, connection):
        sources = self._current(connection, "source")
        source_index = {source["id"]: source for source in sources}
        return {"sources": sources,
                "pages": [self._page_status(page, source_index)
                          for page in self._current(connection, "page")],
                "projects": self._current(connection, "project"),
                "events": self._events(connection)}

    def state(self):
        with self._connection() as connection:
            return self._state(connection)

    def create_source(self, title, content):
        title = _text(title, "title", 200, required=True)
        content = _text(content, "content", 200000)
        item = {"id": uuid.uuid4().hex, "title": title, "content": content,
                "version": 1, "updated_at": _now(),
                "digest": hashlib.sha256(content.encode("utf-8")).hexdigest()}
        with self._connection(write=True) as connection:
            return self._save(connection, "source", item, "created")

    def update_source(self, id, expected_version, title, content):
        title = _text(title, "title", 200, required=True)
        content = _text(content, "content", 200000)
        _version(expected_version)
        with self._connection(write=True) as connection:
            old = self._get(connection, "source", id, expected_version)
            item = {"id": id, "title": title, "content": content,
                    "version": old["version"] + 1, "updated_at": _now(),
                    "digest": hashlib.sha256(content.encode("utf-8")).hexdigest()}
            if "origin" in old:
                item["origin"] = dict(old["origin"])
            return self._save(connection, "source", item, "updated")

    def create_page(self, title, body, source_ids):
        title = _text(title, "title", 200, required=True)
        body = _text(body, "body", 200000)
        with self._connection(write=True) as connection:
            item = {"id": uuid.uuid4().hex, "title": title, "body": body, "version": 1,
                    "source_refs": self._source_refs(connection, source_ids),
                    "review_note": "", "reviewed_at": None, "updated_at": _now(),
                    "status": "unreviewed", "stale_sources": [],
                    "receipt_status": "not_requested"}
            return self._save(connection, "page", item, "created")

    def update_page(self, id, expected_version, title, body, source_ids):
        title = _text(title, "title", 200, required=True)
        body = _text(body, "body", 200000)
        _version(expected_version)
        with self._connection(write=True) as connection:
            old = self._get(connection, "page", id, expected_version)
            item = {"id": id, "title": title, "body": body, "version": old["version"] + 1,
                    "source_refs": self._source_refs(connection, source_ids),
                    "review_note": "", "reviewed_at": None, "updated_at": _now(),
                    "status": "unreviewed", "stale_sources": [],
                    "receipt_status": "not_requested"}
            return self._save(connection, "page", item, "updated")

    def review_page(self, id, expected_version, expected_sources, review_note):
        _version(expected_version)
        review_note = _text(review_note, "review_note", 20000, required=True)
        if not isinstance(expected_sources, dict) or len(expected_sources) > 100:
            raise ValueError("expected_sources must map at most 100 source ids to versions")
        for source_id, version in expected_sources.items():
            if not isinstance(source_id, str) or not source_id or len(source_id) > 100:
                raise ValueError("invalid source id")
            _version(version)
        with self._connection(write=True) as connection:
            old = self._get(connection, "page", id, expected_version)
            source_ids = [ref["id"] for ref in old["source_refs"]]
            if not source_ids:
                raise ValueError("Чтобы отметить основания пересмотренными, сначала добавьте хотя бы один источник")
            refs = self._source_refs(connection, source_ids)
            if expected_sources != {ref["id"]: ref["version"] for ref in refs}:
                raise ConflictError("Page sources changed; compare their current versions before reviewing")
            now = _now()
            item = dict(old, version=old["version"] + 1, source_refs=refs,
                        review_note=review_note, reviewed_at=now, updated_at=now,
                        status="reviewed", stale_sources=[], receipt_status="not_requested")
            return self._save(connection, "page", item, "reviewed")

    def _project_pages(self, connection, page_ids):
        ids = _ids(page_ids, "page_ids")
        for page_id in ids:
            self._get(connection, "page", page_id)
        return ids

    def create_project(self, title, objective, next_action, page_ids):
        title = _text(title, "title", 200, required=True)
        objective = _text(objective, "objective", 200000)
        next_action = _text(next_action, "next_action", 200000)
        with self._connection(write=True) as connection:
            item = {"id": uuid.uuid4().hex, "title": title, "objective": objective,
                    "next_action": next_action, "page_ids": self._project_pages(connection, page_ids),
                    "version": 1, "updated_at": _now()}
            return self._save(connection, "project", item, "created")

    def update_project(self, id, expected_version, title, objective, next_action, page_ids):
        title = _text(title, "title", 200, required=True)
        objective = _text(objective, "objective", 200000)
        next_action = _text(next_action, "next_action", 200000)
        _version(expected_version)
        with self._connection(write=True) as connection:
            old = self._get(connection, "project", id, expected_version)
            item = {"id": id, "title": title, "objective": objective,
                    "next_action": next_action, "page_ids": self._project_pages(connection, page_ids),
                    "version": old["version"] + 1, "updated_at": _now()}
            return self._save(connection, "project", item, "updated")

    def history(self, kind, id):
        if not isinstance(kind, str):
            raise ValueError("unknown entity kind")
        kind = {"sources": "source", "pages": "page", "projects": "project"}.get(kind, kind)
        if kind not in ("source", "page", "project"):
            raise ValueError("unknown entity kind")
        with self._connection() as connection:
            self._get(connection, kind, id)
            rows = connection.execute("""
                SELECT data FROM versions WHERE kind=? AND entity_id=? ORDER BY version
            """, (kind, id)).fetchall()
            return [json.loads(row["data"]) for row in rows]

    def export(self):
        with self._connection() as connection:
            result = self._state(connection)
            result["schema"] = {"name": "second-brain.local-library", "version": 1}
            result["exported_at"] = _now()
            result["connections"] = [dict(row) for row in connection.execute(
                "SELECT id, kind, name, path, active, created_at, updated_at, root_dev, root_ino FROM connections"
            ).fetchall()]
            for item in result["connections"]:
                item["active"] = bool(item["active"])
            result["source_origins"] = [dict(row) for row in connection.execute(
                "SELECT * FROM source_origins ORDER BY connection_id, relative_path"
            ).fetchall()]
            result["versions"] = [
                {"kind": row["kind"], "entity_id": row["entity_id"],
                 "version": row["version"], "data": json.loads(row["data"])}
                for row in connection.execute("""
                    SELECT kind, entity_id, version, data FROM versions
                    ORDER BY kind, entity_id, version
                """).fetchall()]
            return result
