"""The shared folder: the only permanent record of the collection."""

import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import ValidationError

from .models import FORMAT_VERSION, Brief, Entry, Incident, Topic, new_id

FolderState = Literal["missing", "not_writable", "empty", "collection", "other_files"]
Shared = TypeVar("Shared", Topic, Incident, Brief)
SUBFOLDERS = ("items", "sources", "topics", "incidents", "briefs")
SYSTEM_FILES = {".ds_store", "desktop.ini", "thumbs.db", "icon\r", ".localized"}
STARTER_TOPICS = {
    "Ransomware": "Attacks that lock or steal data and demand payment.",
    "Data breaches": "Exposure or theft of personal or confidential data.",
    "Phishing and scams": "Tricking people into giving money, access or information.",
    "Education sector": "Incidents and guidance involving schools, colleges and universities.",
    "AI and security": "AI used in attacks or defense, and the security of AI systems.",
    "Learning standards": "Standards and frameworks for teaching cybersecurity.",
}


class FolderUnavailable(Exception):
    """The shared folder cannot be reached."""


class NotUsable(Exception):
    """The folder is not suitable for a collection."""


class NewerFormat(Exception):
    """The file was written by a newer version of the app."""


class RevisionConflict(Exception):
    def __init__(self, current: Entry):
        super().__init__("This entry was changed somewhere else.")
        self.current = current


class TopicNameTaken(Exception):
    def __init__(self, existing: Topic):
        super().__init__(f"There is already a topic called {existing.name}.")
        self.existing = existing


@dataclass(frozen=True)
class Problem:
    path: Path
    kind: Literal["unreadable", "conflict_copy", "newer_format"]
    detail: str


@dataclass(frozen=True)
class ScanResult:
    entries: list[Entry]
    problems: list[Problem]


def inspect_folder(path: Path) -> FolderState:
    if not path.is_dir():
        return "missing"
    probe = path / f".cybernews-{secrets.token_hex(4)}.tmp"
    try:
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        names = [p.name for p in path.iterdir()]
    except OSError:
        return "not_writable"
    if "collection.json" in names:
        return "collection"
    return "other_files" if any(n.lower() not in SYSTEM_FILES for n in names) else "empty"


class Store:
    def __init__(self, path: Path, name: str):
        self.path = path
        self.name = name

    @classmethod
    def create(cls, path: Path, name: str) -> "Store":
        state = inspect_folder(path)
        if state != "empty":
            raise NotUsable(f"A new collection needs an empty, writable folder; this one is: {state}.")
        for sub in SUBFOLDERS:
            (path / sub).mkdir()
        store = cls(path, name)
        for topic, description in STARTER_TOPICS.items():
            store.save_topic(Topic(id=_starter_id(topic), name=topic, description=description, updated_at=_now()))
        # Written last, so a folder only counts as a collection once it is complete.
        details = {"format_version": FORMAT_VERSION, "id": new_id(), "name": name}
        store._write(path / "collection.json", json.dumps(details, indent=2))
        return store

    @classmethod
    def open(cls, path: Path) -> "Store":
        try:
            details = json.loads((path / "collection.json").read_text(encoding="utf-8"))
        except OSError as e:
            raise FolderUnavailable(f"The shared folder is not available: {path}") from e
        except ValueError as e:
            raise NotUsable("collection.json cannot be read. It may still be syncing.") from e
        if details.get("format_version", 1) > FORMAT_VERSION:
            raise NewerFormat("This collection needs a newer version of the app.")
        return cls(path, details.get("name", path.name))

    # Entries

    def save_new(self, entry: Entry, source_text: str) -> None:
        # Source first, so that a visible entry always has its source.
        self._write(self.path / "sources" / f"{entry.id}.md", source_text)
        self._write_entry(entry)

    def update(self, entry: Entry, source_text: str | None = None) -> Entry:
        if entry.format_version > FORMAT_VERSION:
            raise NewerFormat("This entry was written by a newer version of the app.")
        copies = self._copies(entry.id)
        current = copies[0][1]
        if current.revision != entry.revision:
            raise RevisionConflict(current)
        updated = entry.model_copy(update={"revision": entry.revision + 1, "updated_at": _now()})
        if source_text is not None:
            self._write(self.path / "sources" / f"{entry.id}.md", source_text)
        self._replace(copies, current, updated)
        return updated

    def other_versions(self, entry: Entry) -> list[Entry]:
        """What a sync program kept beside this entry because two computers changed it at the same time."""
        others: list[Entry] = []
        for _, copy in self._copies(entry.id):
            if not any(_same(copy, known) for known in (entry, *others)):
                others.append(copy)
        return others

    def settle(self, keep: Entry, other: Entry) -> None:
        """Choose between two versions. The file with the other one stays in the folder under a name that is not read."""
        copies = self._copies(keep.id)
        newest = copies[0][1]
        if newest not in (keep, other):
            raise RevisionConflict(newest)
        for path, entry in copies:
            if _same(entry, other):
                self._set_aside(path)
        kept = keep if keep == newest else keep.model_copy(update={"revision": newest.revision + 1, "updated_at": _now()})
        self._replace([(p, e) for p, e in copies if not _same(e, other)], keep, kept)

    def _copies(self, id: str) -> list[tuple[Path, Entry]]:
        """Every file with this entry, newest first."""
        self._require_folder()
        copies = [(p, e) for p in (self.path / "items").glob(f"{id}*.json") if (e := _read_entry(p)) and e.id == id]
        if not copies:
            raise KeyError(id)
        return sorted(copies, key=lambda c: (_newest(c[1]), c[0].stem == id), reverse=True)

    def _replace(self, copies: list[tuple[Path, Entry]], old: Entry, new: Entry) -> None:
        """Save a new version without writing over one that it is not based on."""
        main = self.path / "items" / f"{new.id}.json"
        if main.exists() and dict(copies).get(main) != old:
            self._move(main, main.with_name(f"{new.id} (other {secrets.token_hex(4)}).json"))
        self._write_entry(new)
        for path, entry in copies:
            if path != main and entry == old:
                self._set_aside(path)

    def _set_aside(self, path: Path) -> None:
        self._move(path, path.with_name(f"{path.name}.{secrets.token_hex(4)}.old"))

    def _move(self, path: Path, to: Path) -> None:
        try:
            os.replace(path, to)
        except OSError as e:
            raise FolderUnavailable(f"Could not write to the shared folder: {self.path}") from e

    def set_deleted(self, id: str, deleted: bool) -> Entry:
        """Entries are only marked as deleted, so that this syncs and can be undone."""
        return self.update(self.load(id).model_copy(update={"deleted": deleted}))

    def load(self, id: str) -> Entry:
        return self._copies(id)[0][1]

    def source_text(self, id: str) -> str:
        self._require_folder()
        return (self.path / "sources" / f"{id}.md").read_text(encoding="utf-8")

    def scan(self) -> ScanResult:
        self._require_folder()
        best: dict[str, Entry] = {}
        problems: list[Problem] = []
        for path in sorted((self.path / "items").glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if raw.get("format_version", 1) > FORMAT_VERSION:
                    problems.append(Problem(path, "newer_format", "Written by a newer version of the app."))
                entry = Entry.model_validate(raw)
            except (OSError, ValueError, AttributeError) as e:
                if not any(p.path == path for p in problems):
                    problems.append(Problem(path, "unreadable", str(e).splitlines()[0]))
                continue
            if path.stem != entry.id:
                problems.append(Problem(path, "conflict_copy", f"Another copy of entry {entry.id}. Open “{entry.title}” to compare."))
            if entry.id not in best or _newest(entry) > _newest(best[entry.id]):
                best[entry.id] = entry
        return ScanResult(list(best.values()), problems)

    # Topics

    def topics(self) -> list[Topic]:
        return sorted(self._read_all("topics", Topic), key=lambda t: t.name.lower())

    def save_topic(self, topic: Topic) -> None:
        self._write(self.path / "topics" / f"{topic.id}.json", topic.model_dump_json(indent=2))

    def suggest_topic(self, name: str) -> Topic:
        name = " ".join(name.split())
        named = [t for t in self.topics() if t.name.lower() == name.lower()]
        if named:  # a current topic if there is one, otherwise what the merged one became
            return self.resolve_topic(min(named, key=lambda t: t.status == "merged").id)
        topic = Topic(id=new_id(), name=name, status="suggested", updated_at=_now())
        self.save_topic(topic)
        return topic

    def add_topic(self, name: str, description: str = "") -> Topic:
        topic = Topic(id=new_id(), name=self._free_name(name), description=description.strip(), updated_at=_now())
        self.save_topic(topic)
        return topic

    def change_topic(
        self, id: str, *, name: str | None = None, description: str | None = None, approve: bool = False
    ) -> Topic:
        changes = {}
        if name is not None:
            changes["name"] = self._free_name(name, id)
        if description is not None:
            changes["description"] = description.strip()
        if approve:
            changes["status"] = "active"
        return self._change_topic(id, changes)

    def merge_topic(self, id: str, into: str) -> None:
        target = self.resolve_topic(into)
        if target.id == id:
            raise ValueError("A topic cannot be merged into itself.")
        self._change_topic(id, {"status": "merged", "merged_into": target.id})

    def _change_topic(self, id: str, changes: dict) -> Topic:
        topic = next(t for t in self.topics() if t.id == id)
        topic = topic.model_copy(update={**changes, "revision": topic.revision + 1, "updated_at": _now()})
        self.save_topic(topic)
        return topic

    def _topic_named(self, name: str) -> Topic | None:
        return next((t for t in self.topics() if t.status != "merged" and t.name.lower() == name.lower()), None)

    def _free_name(self, name: str, id: str | None = None) -> str:
        name = " ".join(name.split())
        if not name:
            raise ValueError("Enter a name for the topic.")
        if (existing := self._topic_named(name)) and existing.id != id:
            raise TopicNameTaken(existing)
        return name

    def resolve_topic(self, id: str) -> Topic:
        return self.resolved_topics()[id]

    def resolved_topics(self) -> dict[str, Topic]:
        """Every topic id, with the topic it now stands for."""
        return _resolved(self.topics())

    # Incidents

    def incidents(self) -> list[Incident]:
        return self._read_all("incidents", Incident)

    def save_incident(self, incident: Incident) -> None:
        self._write(self.path / "incidents" / f"{incident.id}.json", incident.model_dump_json(indent=2))

    def resolved_incidents(self) -> dict[str, Incident]:
        return _resolved(self.incidents())

    # Briefs. Each version is a file of its own that never changes.

    def briefs(self) -> list[Brief]:
        return sorted(self._read_all("briefs", Brief), key=lambda b: b.created_at, reverse=True)

    def brief(self, id: str) -> Brief:
        for brief in self.briefs():
            if brief.id == id:
                return brief
        raise KeyError(id)

    def save_brief(self, brief: Brief) -> None:
        self._write(self.path / "briefs" / f"{brief.id}.json", brief.model_dump_json(indent=2))

    def fingerprint(self) -> str:
        """Changes whenever an entry, topic or incident file does."""
        self._require_folder()
        files = [
            (p.parent.name, p.name, s.st_mtime_ns, s.st_size)
            for folder in ("items", "topics", "incidents")
            for p in (self.path / folder).glob("*.json")
            if (s := _stat(p))
        ]
        return f"{self.path}:{hashlib.sha256(repr(sorted(files)).encode()).hexdigest()}"

    # Files

    def _read_all(self, folder: str, shape: type[Shared]) -> list[Shared]:
        """The newest copy of each record. Files that are still syncing are left out."""
        self._require_folder()
        best: dict[str, Shared] = {}
        for path in (self.path / folder).glob("*.json"):
            try:
                record = shape.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValidationError, UnicodeDecodeError):
                continue
            if record.id not in best or _newest(record) > _newest(best[record.id]):
                best[record.id] = record
        return list(best.values())

    def _write_entry(self, entry: Entry) -> None:
        self._write(self.path / "items" / f"{entry.id}.json", entry.model_dump_json(indent=2))

    def _require_folder(self) -> None:
        if not (self.path / "items").is_dir():
            raise FolderUnavailable(f"The shared folder is not available: {self.path}")

    def _write(self, path: Path, text: str) -> None:
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        try:
            temporary.write_text(text, encoding="utf-8", newline="\n")
            os.replace(temporary, path)
        except OSError as e:
            temporary.unlink(missing_ok=True)
            raise FolderUnavailable(f"Could not write to the shared folder: {self.path}") from e


def _read_entry(path: Path) -> Entry | None:
    try:
        return Entry.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError, UnicodeDecodeError):
        return None


def _resolved(records: list[Shared]) -> dict[str, Shared]:
    """Follow each merged record to the one that it became part of."""
    known = {r.id: r for r in records}
    resolved = {}
    for id, record in known.items():
        seen = {id}
        while record.merged_into in known and record.merged_into not in seen:
            record = known[record.merged_into]
            seen.add(record.id)
        resolved[id] = record
    return resolved


def _starter_id(name: str) -> str:
    """The same on every machine, in case two people set up one folder before it has synced."""
    return "starter-" + name.lower().replace(" ", "-")


def _same(one: Entry, other: Entry) -> bool:
    return one.model_dump(exclude={"revision", "updated_at"}) == other.model_dump(exclude={"revision", "updated_at"})


def _stat(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def _newest(record: Entry | Topic | Incident | Brief) -> tuple[int, datetime]:
    return (1, record.created_at) if isinstance(record, Brief) else (record.revision, record.updated_at)


def _now() -> datetime:
    return datetime.now(timezone.utc)
