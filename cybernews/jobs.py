"""The queue of things waiting to be read. Kept on this machine only."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from . import files
from .models import BriefRequest, Entry, new_id
from .urls import canonical_url

JobState = Literal["waiting", "reading", "summarizing", "merging", "done", "needs_attention"]
JobKind = Literal["link", "text", "pdf", "reread_page", "reread_text", "group", "brief"]
ADDS_ENTRY = ("link", "text", "pdf")
ACTIVE = ("reading", "summarizing", "merging")
COLUMNS = "id, entry_id, kind, label, url, payload_path, state, message, related_documents, created_at, updated_at"


@dataclass(frozen=True)
class Job:
    id: str
    entry_id: str
    kind: JobKind
    label: str
    url: str | None
    payload_path: Path | None
    state: JobState
    message: str | None
    related_documents: list[str]
    created_at: datetime
    updated_at: datetime


class JobQueue:
    def __init__(self, path: Path):
        self._path = path
        self._payloads = path.parent / "payloads"
        self._payloads.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS jobs (
                    number INTEGER PRIMARY KEY, id TEXT UNIQUE, entry_id TEXT, kind TEXT, label TEXT, url TEXT,
                    canonical TEXT, payload_path TEXT, state TEXT, message TEXT, related_documents TEXT,
                    created_at TEXT, updated_at TEXT)"""
            )

    def add_link(self, url: str, label: str | None = None) -> Job:
        with self._db() as db:
            row = db.execute(
                "SELECT id FROM jobs WHERE canonical = ? AND state != 'done'", (canonical_url(url),)
            ).fetchone()
        return self.get(row[0]) if row else self._add("link", label or url, url)

    def add_text(self, text: str, url: str | None = None) -> Job:
        label = url or " ".join(text.split())[:60]
        return self._add("text", label, url, text.encode("utf-8"), ".txt")

    def add_pdf(self, data: bytes, filename: str) -> Job:
        return self._add("pdf", filename, None, data, ".pdf")

    def add_reread(self, entry: Entry, download: bool) -> Job:
        """Read an entry again, from its web page or from the text saved with it."""
        if job := self._still_running("entry_id = ? AND kind LIKE 'reread%'", entry.id):
            return job
        kind = "reread_page" if download else "reread_text"
        return self._add(kind, f"Read again: {entry.title}", entry.url, entry_id=entry.id)

    def add_group(self) -> Job:
        """Look through all entries for reports of the same event."""
        return self._still_running("kind = 'group'") or self._add("group", "Find reports of the same event", None)

    def _still_running(self, condition: str, *values: str) -> Job | None:
        """An unfinished job like this. One that failed is removed, so that a new one can take its place."""
        with self._db() as db:
            found = db.execute(f"SELECT id, state FROM jobs WHERE state != 'done' AND {condition}", values).fetchall()
        for id, state in found:
            if state != "needs_attention":
                return self.get(id)
            self.remove(id)
        return None

    def add_brief(self, request: BriefRequest) -> Job:
        data = request.model_dump_json().encode("utf-8")
        return self._add("brief", request.title, None, data, ".json", entry_id=request.id)

    def attach_text(self, id: str, text: str) -> None:
        """Use pasted text in place of a page that could not be read."""
        path = self._payloads / f"{id}.txt"
        path.write_bytes(text.encode("utf-8"))
        self.source_cache(id).unlink(missing_ok=True)
        self._update(id, payload_path=str(path), state="waiting", message=None)

    def get(self, id: str) -> Job:
        with self._db() as db:
            row = db.execute(f"SELECT {COLUMNS} FROM jobs WHERE id = ?", (id,)).fetchone()
        if row is None:
            raise KeyError(id)
        return _job(row)

    def all(self) -> list[Job]:
        with self._db() as db:
            return [_job(r) for r in db.execute(f"SELECT {COLUMNS} FROM jobs ORDER BY number DESC")]

    def retry(self, id: str) -> None:
        self._update(id, state="waiting", message=None)

    def claim_next(self) -> Job | None:
        with self._db() as db:
            row = db.execute(
                f"""UPDATE jobs SET state = 'reading', message = NULL, updated_at = ?
                    WHERE number = (
                        SELECT number FROM jobs WHERE state = 'waiting' ORDER BY kind != 'brief', number LIMIT 1) RETURNING {COLUMNS}""",
                (_now(),),
            ).fetchone()
        return _job(row) if row else None

    def set_state(self, id: str, state: JobState, message: str | None = None) -> None:
        self._update(id, state=state, message=message)

    def set_related(self, id: str, documents: list[str]) -> None:
        self._update(id, related_documents=json.dumps(documents))

    def explain_waiting(self, message: str, state: JobState = "waiting") -> None:
        """Say why nothing that is waiting can start."""
        with self._db() as db:
            db.execute(
                "UPDATE jobs SET message = ?, state = ?, updated_at = ? WHERE state = 'waiting'", (message, state, _now())
            )

    def return_interrupted(self) -> None:
        with self._db() as db:
            db.execute(f"UPDATE jobs SET state = 'waiting' WHERE state IN {ACTIVE}")

    def source_cache(self, id: str) -> Path:
        return self._payloads / f"{id}.source.json"

    def save_source(self, id: str, data: bytes) -> None:
        """Keep what was read, so that a retry does not download it again."""
        files.write(self.source_cache(id), data)

    def discard_contents(self, id: str) -> None:
        for path in self._payloads.glob(f"{id}.*"):
            path.unlink(missing_ok=True)

    def remove(self, id: str) -> bool:
        """False if work on it has started."""
        with self._db() as db:
            removed = db.execute(f"DELETE FROM jobs WHERE id = ? AND state NOT IN {ACTIVE}", (id,)).rowcount > 0
        if removed:
            self.discard_contents(id)
        return removed

    def _add(
        self,
        kind: JobKind,
        label: str,
        url: str | None,
        data: bytes | None = None,
        suffix: str = "",
        entry_id: str | None = None,
    ) -> Job:
        id, now = new_id(), _now()
        canonical = canonical_url(url) if url and kind in ADDS_ENTRY else None  # used to spot a link added twice
        path = None
        if data is not None:
            path = self._payloads / f"{id}{suffix}"
            path.write_bytes(data)
        with self._db() as db:
            db.execute(
                """INSERT INTO jobs (id, entry_id, kind, label, url, canonical, payload_path, state,
                   related_documents, created_at, updated_at) VALUES (?,?,?,?,?,?,?,'waiting','[]',?,?)""",
                (id, entry_id or new_id(), kind, label, url, canonical, str(path) if path else None, now, now),
            )
        return self.get(id)

    def _update(self, id: str, **values) -> None:
        values["updated_at"] = _now()
        columns = ", ".join(f"{name} = ?" for name in values)
        with self._db() as db:
            db.execute(f"UPDATE jobs SET {columns} WHERE id = ?", (*values.values(), id))

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()


def _job(row: tuple) -> Job:
    id, entry_id, kind, label, url, payload, state, message, related, created, updated = row
    return Job(
        id=id,
        entry_id=entry_id,
        kind=kind,
        label=label,
        url=url,
        payload_path=Path(payload) if payload else None,
        state=state,
        message=message,
        related_documents=json.loads(related or "[]"),
        created_at=datetime.fromisoformat(created),
        updated_at=datetime.fromisoformat(updated),
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
