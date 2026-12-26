"""The queue of things waiting to be read. Kept on this machine only."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from .models import new_id
from .urls import canonical_url

JobState = Literal["waiting", "reading", "summarizing", "merging", "done", "needs_attention"]
ACTIVE = ("reading", "summarizing", "merging")
COLUMNS = "id, entry_id, kind, label, url, payload_path, state, message, related_documents, created_at, updated_at"


@dataclass(frozen=True)
class Job:
    id: str
    entry_id: str
    kind: Literal["link", "text", "pdf"]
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

    def add_link(self, url: str) -> Job:
        with self._db() as db:
            row = db.execute(
                "SELECT id FROM jobs WHERE canonical = ? AND state != 'done'", (canonical_url(url),)
            ).fetchone()
        return self.get(row[0]) if row else self._add("link", url, url)

    def add_text(self, text: str, url: str | None = None) -> Job:
        label = url or " ".join(text.split())[:60]
        return self._add("text", label, url, text.encode("utf-8"), ".txt")

    def add_pdf(self, data: bytes, filename: str) -> Job:
        return self._add("pdf", filename, None, data, ".pdf")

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
                    WHERE number = (SELECT MIN(number) FROM jobs WHERE state = 'waiting') RETURNING {COLUMNS}""",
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

    def discard_contents(self, id: str) -> None:
        for path in self._payloads.glob(f"{id}.*"):
            path.unlink(missing_ok=True)

    def remove(self, id: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM jobs WHERE id = ?", (id,))
        self.discard_contents(id)

    def _add(self, kind: str, label: str, url: str | None, data: bytes | None = None, suffix: str = "") -> Job:
        id, now = new_id(), _now()
        path = None
        if data is not None:
            path = self._payloads / f"{id}{suffix}"
            path.write_bytes(data)
        with self._db() as db:
            db.execute(
                """INSERT INTO jobs (id, entry_id, kind, label, url, canonical, payload_path, state,
                   related_documents, created_at, updated_at) VALUES (?,?,?,?,?,?,?,'waiting','[]',?,?)""",
                (id, new_id(), kind, label, url, canonical_url(url) if url else None, str(path) if path else None, now, now),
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
