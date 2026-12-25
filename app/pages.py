"""Local editor for the user pages attached to a Journal's project."""

from contextlib import contextmanager
import json
from uuid import uuid4

from app.store import ConflictError, _ids, _now, _text, _version


@contextmanager
def _snapshot(journal, write=False):
    store = journal._store
    try:
        with store._connection(write=write) as db:
            project, scope, _ = journal._load(db)
            yield db, project, scope
    except ConflictError:
        raise
    except (KeyError, TypeError, AttributeError, IndexError, ValueError):
        raise ValueError("Invalid page or brain data") from None


def _public(page):
    return {key: page[key] for key in ("id", "version", "title", "body")}


def _attached(db, project, scope, page_id):
    if (type(page_id) is not str or not project or page_id not in project["page_ids"]
            or (scope and page_id == scope["page_id"])):
        raise ValueError("Invalid page")
    head = db.execute("""
        SELECT current_version FROM entities WHERE kind='page' AND entity_id=?
    """, (page_id,)).fetchone()
    rows = db.execute("""
        SELECT version, data FROM versions WHERE kind='page' AND entity_id=? ORDER BY version
    """, (page_id,)).fetchall()
    if not head or not rows or head[0] != len(rows):
        raise ValueError("Invalid page history")
    pages = []
    for version, row in enumerate(rows, 1):
        page = json.loads(row["data"])
        if (row["version"] != version or page["id"] != page_id
                or _version(page["version"]) != version
                or type(page["title"]) is not str or type(page["body"]) is not str):
            raise ValueError("Invalid page version")
        pages.append(page)
    return pages


def save_page(journal, title: str, body: str, page_id=None, expected_version=None) -> dict:
    if type(title) is not str or type(body) is not str:
        raise ValueError("Expected text")
    title = _text(title, "title", 200, required=True)
    body = _text(body, "body", 200000)
    store = journal._store
    with _snapshot(journal, write=True) as (db, project, scope):
        creating = page_id is None
        if creating:
            if expected_version is not None:
                raise ValueError("Unexpected version")
            if project and len(project["page_ids"]) >= (100 if scope else 99):
                raise ValueError("Project full")
            page_id = uuid4().hex
            version, refs = 1, []
        else:
            _version(expected_version)
            old = _attached(db, project, scope, page_id)[-1]
            if old["version"] != expected_version:
                raise ConflictError("This page changed, reload before saving")
            version, refs = expected_version + 1, old["source_refs"]
            _ids([ref["id"] for ref in refs], "source_ids")
            for ref in refs:
                _version(ref["version"])

        now = _now()
        page = dict(id=page_id, version=version, title=title, body=body, updated_at=now,
                    source_refs=refs, review_note="", reviewed_at=None, status="unreviewed",
                    stale_sources=[], receipt_status="not_requested")
        if refs:
            sources = {s["id"]: s for s in store._current(db, "source")}
            page = store._page_status(page, sources)
        store._save(db, "page", page, "created" if creating else "updated")
        if creating:
            if project is None:
                project = dict(id=uuid4().hex, version=0, title="Second brain",
                               objective="", next_action="", page_ids=[])
            project.update(version=project["version"] + 1, updated_at=now,
                           page_ids=store._project_pages(db, project["page_ids"] + [page_id]))
            store._save(db, "project", project, "created" if project["version"] == 1 else "updated")
        return _public(page)


def history(journal, page_id: str) -> list:
    with _snapshot(journal) as (db, project, scope):
        return [_public(page) for page in _attached(db, project, scope, page_id)]
