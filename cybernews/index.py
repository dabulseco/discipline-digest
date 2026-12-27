"""A search index on this machine. It can be deleted at any time and is rebuilt from the shared folder."""

import hashlib
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field

from .models import Entry
from .store import FolderUnavailable, Problem, Store

SCHEMA = 5
Status = Literal["active", "deleted", "failed_draft", "passage_missing", "duplicate"]
LISTS = ("sectors", "attack_types", "organizations", "audience", "grade_levels")


class Filters(BaseModel):
    topic_ids: list[str] = Field(default_factory=list)
    kinds: list[str] = Field(default_factory=list)
    date_from: date | None = None
    date_to: date | None = None
    sectors: list[str] = Field(default_factory=list)
    attack_types: list[str] = Field(default_factory=list)
    organizations: list[str] = Field(default_factory=list)
    publishers: list[str] = Field(default_factory=list)
    audience: list[str] = Field(default_factory=list)
    grade_levels: list[str] = Field(default_factory=list)
    status: Status = "active"


class Row(BaseModel):
    id: str
    title: str
    kind: str
    publisher: str | None
    published_on: date | None
    added_on: date
    created_at: datetime
    topics: list[str]
    duplicate_of: str | None
    has_failed_draft: bool
    passage_missing: bool
    deleted: bool
    incident_id: str | None
    incident_name: str | None
    suggestions: list[str]  # entries that may report the same event


class _Record(BaseModel):
    row: Row
    topic_ids: list[str]
    lists: dict[str, list[str]]

    def matches(self, f: Filters) -> bool:
        row = self.row
        when = row.published_on or row.added_on
        status = {
            "active": True,
            "deleted": row.deleted,
            "failed_draft": row.has_failed_draft,
            "passage_missing": row.passage_missing,
            "duplicate": row.duplicate_of is not None,
        }
        return (
            row.deleted == (f.status == "deleted")
            and status[f.status]
            and (not f.topic_ids or bool(set(f.topic_ids) & set(self.topic_ids)))
            and (not f.kinds or row.kind in f.kinds)
            and (not f.publishers or row.publisher in f.publishers)
            and all(not (chosen := getattr(f, name)) or set(chosen) & set(self.lists[name]) for name in LISTS)
            and (f.date_from is None or when >= f.date_from)
            and (f.date_to is None or when <= f.date_to)
        )


class Index:
    def __init__(self, path: Path):
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._prepare()
        except sqlite3.OperationalError:
            raise
        except sqlite3.DatabaseError:  # damaged
            path.unlink()
            self._prepare()

    def sync(self, store: Store) -> list[Problem]:
        fingerprint = store.fingerprint()
        with self._db() as db:
            saved = dict(db.execute("SELECT key, value FROM meta"))
            if saved.get("fingerprint") == fingerprint:
                return [Problem(Path(p), kind, detail) for p, kind, detail in json.loads(saved["problems"])]

        result = store.scan()
        topics, incidents = store.resolved_topics(), store.resolved_incidents()
        entries = sorted(result.entries, key=lambda e: (e.created_at, e.id))
        originals: dict[str, str] = {}
        complete = not any(p.kind == "unreadable" for p in result.problems)  # otherwise try again next time

        def version_of(entry: Entry) -> str:
            return f"{store.path}:{entry.revision}:{entry.updated_at.isoformat()}"

        # Read before writing begins: a folder that still has to download files would lock out the rest of the app.
        with self._db() as db:
            versions = dict(db.execute("SELECT id, version FROM entries"))
        sources: dict[str, str] = {}
        for entry in entries:
            if versions.get(entry.id) != version_of(entry):
                try:
                    sources[entry.id] = store.source_text(entry.id)
                except (FolderUnavailable, OSError, UnicodeDecodeError):  # not synced yet
                    pass
        with self._db() as db:
            _begin_writing(db)
            versions = dict(db.execute("SELECT id, version FROM entries"))
            gone = set(versions) - {e.id for e in entries}
            db.executemany("DELETE FROM entries WHERE id = ?", [(i,) for i in gone])
            db.executemany("DELETE FROM words WHERE id = ?", [(i,) for i in gone])
            db.executemany("DELETE FROM vectors WHERE id = ?", [(i,) for i in gone])
            for position, entry in enumerate(entries):
                canonical = None if entry.deleted else entry.canonical_url
                original = originals.setdefault(canonical, entry.id) if canonical else entry.id
                record = _record(entry, None if original == entry.id else original, topics, incidents)
                version = version_of(entry)
                if versions.get(entry.id) != version:
                    if entry.id not in sources:
                        version, complete = "", False  # try again next time
                    source = sources.get(entry.id, "")
                    db.execute("DELETE FROM words WHERE id = ?", (entry.id,))
                    db.execute("INSERT INTO words VALUES (?,?,?,?)", (entry.id, entry.title, _notes(entry), source))
                db.execute(
                    "INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?)",
                    (entry.id, version, canonical, position, record.model_dump_json(), _meaning(entry)),
                )
            problems = json.dumps([(str(p.path), p.kind, p.detail) for p in result.problems])
            db.executemany(
                "INSERT OR REPLACE INTO meta VALUES (?,?)",
                [("fingerprint", fingerprint if complete else ""), ("problems", problems)],
            )
        return result.problems

    def search(
        self,
        text: str = "",
        filters: Filters = Filters(),
        sort: Literal["added", "published", "relevance"] = "added",
        any_word: bool = False,
    ) -> list[Row]:
        # Quoting each word keeps punctuation from being read as search commands.
        words = [f'"{w}"*' for w in re.findall(r"[^\s\"]+", text) if any(c.isalnum() for c in w)]
        with self._db() as db:
            if words:
                found = db.execute(
                    """SELECT data FROM words JOIN entries USING (id) WHERE words MATCH ?
                       ORDER BY bm25(words, 0, 10, 4, 1), position DESC""",
                    ((" OR " if any_word else " ").join(words),),
                )
            else:
                found = db.execute("SELECT data FROM entries ORDER BY position DESC")
            records = [r for (data,) in found if (r := _Record.model_validate_json(data)).matches(filters)]
            if sort != "relevance":
                order = dict(db.execute("SELECT id, position FROM entries"))
                records.sort(key=lambda r: order[r.row.id], reverse=True)
        if sort == "published":
            records.sort(key=lambda r: r.row.published_on or r.row.added_on, reverse=True)
        return [r.row for r in records]

    def missing_vectors(self, model: str) -> list[tuple[str, str]]:
        """Entries, with their wording, that cannot be found by meaning yet or have changed since."""
        with self._db() as db:
            done = dict(db.execute("SELECT id, wording FROM vectors WHERE model = ?", (model,)))
            entries = db.execute("SELECT id, data, meaning FROM entries ORDER BY position DESC").fetchall()
        return [
            (id, text)
            for id, data, text in entries
            if done.get(id) != _hash(text) and not _Record.model_validate_json(data).row.deleted
        ]

    def save_vectors(self, model: str, vectors: dict[str, tuple[str, list[float]]]) -> None:
        """Each entry id with the wording that was used and its vector."""
        with self._db() as db:
            db.executemany(
                "INSERT OR REPLACE INTO vectors VALUES (?,?,?,?)",
                [(id, model, _hash(text), np.asarray(v, "<f4").tobytes()) for id, (text, v) in vectors.items()],
            )

    def related(
        self,
        vector: list[float],
        model: str,
        filters: Filters = Filters(),
        limit: int = 10,
        among: set[str] | None = None,
    ) -> list[Row]:
        """The entries closest in meaning, closest first. Scores differ too much between models to set a cut-off."""
        with self._db() as db:
            found = db.execute(
                "SELECT entries.data, vectors.data FROM vectors JOIN entries USING (id) WHERE model = ?", (model,)
            ).fetchall()
        wanted = np.asarray(vector, "<f4")
        usable = [
            (r.row, np.frombuffer(v, "<f4"))
            for data, v in found
            if len(v) == wanted.nbytes
            and (r := _Record.model_validate_json(data)).matches(filters)
            and (among is None or r.row.id in among)
        ]
        if not usable:
            return []
        matrix = np.stack([v for _, v in usable])
        lengths = np.linalg.norm(matrix, axis=1) * np.linalg.norm(wanted)
        scores = matrix @ wanted / np.where(lengths == 0, 1, lengths)
        return [usable[i][0] for i in np.argsort(-scores, kind="stable")[:limit]]

    def related_to(self, id: str, model: str, among: set[str], limit: int = 5) -> list[Row]:
        """Which of some entries are closest in meaning to one that is already in the index."""
        with self._db() as db:
            own = db.execute("SELECT data FROM vectors WHERE id = ? AND model = ?", (id, model)).fetchone()
        if own is None:
            return []
        return self.related(np.frombuffer(own[0], "<f4").tolist(), model, limit=limit, among=among - {id})

    def has_url(self, canonical: str) -> bool:
        with self._db() as db:
            return db.execute("SELECT 1 FROM entries WHERE canonical = ?", (canonical,)).fetchone() is not None

    def topic_counts(self) -> dict[str, int]:
        with self._db() as db:
            records = [_Record.model_validate_json(d) for (d,) in db.execute("SELECT data FROM entries")]
        return dict(Counter(t for r in records if not r.row.deleted for t in r.topic_ids))

    def facets(self) -> dict[str, list[str]]:
        """Every value there is to filter by."""
        with self._db() as db:
            records = [_Record.model_validate_json(d) for (d,) in db.execute("SELECT data FROM entries")]
        records = [r for r in records if not r.row.deleted]
        return {
            "kinds": sorted({r.row.kind for r in records}),
            "publishers": sorted({r.row.publisher for r in records if r.row.publisher}, key=str.lower),
            **{name: sorted({v for r in records for v in r.lists[name]}, key=str.lower) for name in LISTS},
        }

    def _prepare(self) -> None:
        with self._db() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA:
                return
            _begin_writing(db)
            if db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA:  # made by another program in the meantime
                return
            for table in ("meta", "entries", "words", "vectors"):
                db.execute(f"DROP TABLE IF EXISTS {table}")
            db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            db.execute(
                """CREATE TABLE entries (
                    id TEXT PRIMARY KEY, version TEXT, canonical TEXT, position INTEGER, data TEXT, meaning TEXT)"""
            )
            db.execute("CREATE TABLE vectors (id TEXT, model TEXT, wording TEXT, data BLOB, PRIMARY KEY (id, model))")
            db.execute(
                """CREATE VIRTUAL TABLE words USING fts5(id UNINDEXED, title, notes, source,
                    tokenize = 'porter unicode61 remove_diacritics 2')"""
            )
            db.execute(f"PRAGMA user_version = {SCHEMA}")

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()


def _begin_writing(db: sqlite3.Connection) -> None:
    """Wait for other programs to finish writing. A search table would otherwise fail at once with "database is locked"."""
    db.execute("BEGIN IMMEDIATE")


def _record(entry: Entry, duplicate_of: str | None, topics: dict, incidents: dict) -> _Record:
    incident = incidents.get(entry.incident_id)
    current = {t.id: t.name for id in entry.topic_ids if (t := topics.get(id))}
    row = Row(
        id=entry.id,
        title=entry.title,
        kind=entry.kind,
        publisher=entry.publisher,
        published_on=entry.published_on,
        added_on=entry.created_at.astimezone().date(),
        created_at=entry.created_at,
        topics=list(current.values()),
        duplicate_of=duplicate_of,
        has_failed_draft=any(d.status == "failed" for d in entry.drafts),
        passage_missing=any(not f.passage_found for f in entry.summary.key_facts),
        deleted=entry.deleted,
        incident_id=incident.id if incident else entry.incident_id,
        incident_name=incident.name if incident else None,
        suggestions=entry.incident_suggestions,
    )
    return _Record(row=row, topic_ids=list(current), lists={name: getattr(entry, name) for name in LISTS})


def _notes(entry: Entry) -> str:
    s = entry.summary
    lists = [entry.tags, entry.organizations, entry.sectors, entry.attack_types, entry.skills, s.lessons]
    parts = [s.overview, entry.user_notes, *(f.statement for f in s.key_facts), *(x for values in lists for x in values)]
    return "\n".join(parts)


def _meaning(entry: Entry) -> str:
    return "\n".join([entry.title, entry.summary.overview, *(f.statement for f in entry.summary.key_facts)])


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()
