"""The shared folder: the only permanent record of the collection."""

import hashlib
import json
import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import ValidationError

from . import documents, files
from .models import FORMAT_VERSION, Brief, Entry, Incident, Profile, Topic, new_id
from .settings import app_dir

FolderState = Literal["missing", "not_writable", "empty", "collection", "incomplete", "other_files"]
Shared = TypeVar("Shared", Topic, Incident, Brief)
Record = TypeVar("Record", Entry, Topic, Incident)
PROFILE_VERSION = 2  # of collection.json only, so that an app that knows no profiles does not open it
SUBFOLDERS = ("items", "sources", "topics", "incidents", "briefs")
FOLDERS = {Entry: "items", Topic: "topics", Incident: "incidents", Brief: "briefs"}
WHERE_TO_COMPARE = {
    Topic: "Another copy of topic “{}”. Open the Topics page to compare.",
    Incident: "Another copy of event “{}”. Open one of its reports in the Library to compare.",
}
COPIES = {".docx": documents.as_word, ".html": documents.as_html}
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
    def __init__(self, current: "Entry | Topic | Incident"):
        what = {Topic: "topic", Incident: "event"}.get(type(current), "entry")
        super().__init__(f"This {what} was changed somewhere else.")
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
    names = [n for n in names if n.lower() not in SYSTEM_FILES]
    if names and set(names) <= set(SUBFOLDERS):
        return "incomplete"
    return "other_files" if names else "empty"


def collection_id(path: Path) -> str | None:
    """None if there is no collection there, or it cannot be read now."""
    try:
        return json.loads(files.read(path / "collection.json")).get("id")
    except (OSError, ValueError, AttributeError):
        return None


class Store:
    def __init__(self, path: Path, name: str, profile: Profile | None = None):
        self.path = path
        self.name = name
        self.profile = profile

    @classmethod
    def create(
        cls, path: Path, name: str, profile: Profile | None = None, topics: dict[str, str] | None = None
    ) -> "Store":
        """With a profile, `topics` gives the names and descriptions of the topics to start with."""
        state = inspect_folder(path)
        if state != "empty":
            raise NotUsable(f"A new collection needs an empty, writable folder; this one is: {state}.")
        store, made, saved = cls(path, name, profile), [], []
        # The same ids everywhere, so that two people who set up the same folder do not get every topic twice.
        starters = (topics or {}) if profile else STARTER_TOPICS
        try:
            for sub in SUBFOLDERS:
                (path / sub).mkdir()
                made.append(path / sub)
            for topic, description in starters.items():
                saved.append(_starter_id(topic) if not profile else new_id())
                store.save_topic(Topic(id=saved[-1], name=topic, description=description, updated_at=_now()))
            # Written last, so a folder only counts as a collection once it is complete.
            details = {"format_version": FORMAT_VERSION, "id": new_id(), "name": name}
            if profile:
                details |= {"format_version": PROFILE_VERSION, "profile": profile.model_dump()}
            store._write(path / "collection.json", json.dumps(details, indent=2))
        except (OSError, FolderUnavailable) as e:
            # Take away only what was made here, so that the folder can be used once the problem is solved.
            with suppress(OSError):
                for topic_id in saved:
                    (path / "topics" / f"{topic_id}.json").unlink(missing_ok=True)
                for sub in made:
                    sub.rmdir()
            reason = (e.strerror if isinstance(e, OSError) else None) or str(e)
            raise FolderUnavailable(f"The collection could not be set up in this folder. {reason}") from e
        return store

    @classmethod
    def open(cls, path: Path) -> "Store":
        try:
            details = json.loads((path / "collection.json").read_text(encoding="utf-8"))
        except OSError as e:
            raise FolderUnavailable(f"The shared folder is not available: {path}") from e
        except ValueError as e:
            raise NotUsable("collection.json cannot be read. It may still be syncing.") from e
        if details.get("format_version", 1) > PROFILE_VERSION:
            raise NewerFormat("This collection needs a newer version of the app.")
        try:
            profile = Profile.model_validate(details["profile"]) if details.get("profile") else None
        except ValidationError as e:
            raise NotUsable("collection.json does not say clearly what this collection is about.") from e
        return cls(path, details.get("name", path.name), profile)

    # Entries

    def save_new(self, entry: Entry, source_text: str) -> None:
        # Source first, so that a visible entry always has its source.
        self._write(self.path / "sources" / f"{entry.id}.md", source_text)
        self._write_entry(entry)

    def update(self, entry: Entry, source_text: str | None = None) -> Entry:
        if entry.format_version > FORMAT_VERSION:
            raise NewerFormat("This entry was written by a newer version of the app.")
        with self._alone():
            copies = self._copies(Entry, entry.id)
            current = copies[0][1]
            if current.revision != entry.revision:
                raise RevisionConflict(current)
            updated = _next(current, entry)
            if source_text is None:
                self._replace(copies, current, updated)
                return updated
            source, old = self.path / "sources" / f"{entry.id}.md", None
            with suppress(OSError, UnicodeDecodeError):  # not synced yet
                old = source.read_text(encoding="utf-8")
            self._write(source, source_text)
            try:
                self._replace(copies, current, updated)
            except FolderUnavailable:
                if old is not None:  # a summary must never sit beside text that it was not made from
                    with suppress(FolderUnavailable):
                        self._write(source, old)
                raise
            return updated

    def other_versions(self, entry: Entry) -> list[Entry]:
        """What a sync program kept beside this entry because two computers changed it at the same time."""
        return _others(entry, [copy for _, copy in self._copies(Entry, entry.id)])

    def settle(self, keep: Record, other: Record) -> None:
        """Choose between two versions. The file with the other one stays in the folder under a name that is not read."""
        with self._alone():
            copies = self._copies(type(keep), keep.id)
            newest = copies[0][1]
            if newest not in (keep, other):
                raise RevisionConflict(newest)
            for path, record in copies:
                if _same(record, other):
                    self._set_aside(path)
            kept = keep if keep == newest else _next(newest, keep)
            self._replace([(p, r) for p, r in copies if not _same(r, other)], keep, kept)

    def _copies(self, shape: type[Record], id: str) -> list[tuple[Path, Record]]:
        """Every file with this record, newest first."""
        self._require_folder()
        paths = (self.path / FOLDERS[shape]).glob(f"{id}*.json")
        copies = [(p, r) for p in paths if (r := _read(p, shape)) and r.id == id]
        if not copies:
            raise KeyError(id)
        return sorted(copies, key=lambda c: (_newest(c[1]), c[0].stem == id), reverse=True)

    def _replace(self, copies: list[tuple[Path, Record]], old: Record, new: Record) -> None:
        """Save a new version without writing over one that it is not based on."""
        main = self.path / FOLDERS[type(new)] / f"{new.id}.json"
        based_on = dict(copies).get(main)
        if main.exists() and not (based_on and _same(based_on, old)):
            self._move(main, main.with_name(f"{new.id} (other {secrets.token_hex(4)}).json"))
        if isinstance(new, Entry):
            self._write_entry(new)
        else:
            self._write(main, new.model_dump_json(indent=2))
        for path, record in copies:
            if path != main and _same(record, old):
                with suppress(FolderUnavailable):  # the new version is saved, so this can wait until someone settles it
                    self._set_aside(path)

    def _set_aside(self, path: Path) -> None:
        self._move(path, path.with_name(f"{path.name}.{secrets.token_hex(4)}.old"))

    def _move(self, path: Path, to: Path) -> None:
        try:
            files.replace(path, to)
        except OSError as e:
            raise self._not_written(e) from e

    @contextmanager
    def _alone(self) -> Iterator[None]:
        """Keep the app and the runner, which share this computer, from changing the collection at the same moment."""
        name = hashlib.sha256(str(self.path.resolve()).encode()).hexdigest()[:12]
        with files.lock(app_dir() / f"collection-{name}.lock", wait=30) as mine:
            if not mine:
                raise FolderUnavailable("Another change is still being saved. Try again in a moment.")
            yield

    def set_deleted(self, id: str, deleted: bool) -> Entry:
        """Entries are only marked as deleted, so that this syncs and can be undone."""
        return self.update(self.load(id).model_copy(update={"deleted": deleted}))

    def load(self, id: str) -> Entry:
        return self._copies(Entry, id)[0][1]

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
        for shape, detail in WHERE_TO_COMPARE.items():
            for record, _ in self.conflicts(shape):
                path = self.path / FOLDERS[shape] / f"{record.id}.json"
                problems.append(Problem(path, "conflict_copy", detail.format(record.name)))
        return ScanResult(list(best.values()), problems)

    def conflicts(self, shape: type[Topic] | type[Incident]) -> list[tuple[Topic | Incident, Topic | Incident]]:
        """The version in use and another one, for each record that two computers changed at the same time."""
        found = []
        for copies in self._by_id(shape).values():
            newest = max(copies, key=_newest)
            found += [(newest, other) for other in _others(newest, copies)]
        return found

    # Topics

    def topics(self) -> list[Topic]:
        return sorted(self._read_all(Topic), key=lambda t: t.name.lower())

    def save_topic(self, topic: Topic) -> None:
        self._write(self.path / "topics" / f"{topic.id}.json", topic.model_dump_json(indent=2))

    def suggest_topic(self, name: str) -> Topic:
        name = " ".join(name.split())
        with self._alone():
            named = [t for t in self.topics() if t.name.lower() == name.lower()]
            if named:  # a current topic if there is one, otherwise what the merged one became
                return self.resolve_topic(min(named, key=lambda t: t.status == "merged").id)
            topic = Topic(id=new_id(), name=name, status="suggested", updated_at=_now())
            self.save_topic(topic)
            return topic

    def add_topic(self, name: str, description: str = "") -> Topic:
        with self._alone():
            topic = Topic(id=new_id(), name=self._free_name(name), description=description.strip(), updated_at=_now())
            self.save_topic(topic)
            return topic

    def change_topic(
        self, id: str, *, name: str | None = None, description: str | None = None, approve: bool = False
    ) -> Topic:
        changes = {}
        with self._alone():
            if name is not None:
                changes["name"] = self._free_name(name, id)
            if description is not None:
                changes["description"] = description.strip()
            if approve:
                changes["status"] = "active"
            return self._change(Topic, id, changes)

    def merge_topic(self, id: str, into: str) -> None:
        with self._alone():
            target = self.resolve_topic(into)
            if target.id == id:
                raise ValueError("A topic cannot be merged into itself.")
            self._change(Topic, id, {"status": "merged", "merged_into": target.id})

    def _change(self, shape: type[Shared], id: str, changes: dict) -> Shared:
        copies = self._copies(shape, id)
        current = next(r for r in self._read_all(shape) if r.id == id)
        changed = _next(current, current.model_copy(update=changes))
        self._replace(copies, copies[0][1], changed)
        return changed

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
        return self._read_all(Incident)

    def save_incident(self, incident: Incident) -> None:
        self._write(self.path / "incidents" / f"{incident.id}.json", incident.model_dump_json(indent=2))

    def merge_incident(self, id: str, into: str) -> None:
        with self._alone():
            self._change(Incident, id, {"status": "merged", "merged_into": into})

    def resolved_incidents(self) -> dict[str, Incident]:
        return _resolved(self.incidents())

    # Briefs. Each version is a file of its own that never changes.

    def briefs(self) -> list[Brief]:
        return sorted(self._read_all(Brief), key=lambda b: b.created_at, reverse=True)

    def brief(self, id: str) -> Brief:
        for brief in self.briefs():
            if brief.id == id:
                return brief
        raise KeyError(id)

    def save_brief(self, brief: Brief) -> None:
        self._write(self.path / "briefs" / f"{brief.id}.json", brief.model_dump_json(indent=2))

    def documents(self, brief: Brief) -> list[Path]:
        """The Word file and web page made from a brief, if they are there."""
        found = [p for end in COPIES for p in (self.path / "briefs").glob(f"{brief.id} *{end}")]
        return sorted(found, key=lambda p: (list(COPIES).index(p.suffix), p.name))

    def save_documents(self, brief: Brief) -> list[Path]:
        """Make the copies that are missing. One that is there may hold someone's changes, so it is left alone."""
        self._require_folder()
        there = {p.suffix for p in self.documents(brief)}
        for end, make in COPIES.items():
            if end not in there:
                self._write(self.path / "briefs" / f"{documents.file_name(brief)}{end}", make(brief))
        return self.documents(brief)

    def fingerprint(self) -> str:
        """Changes whenever an entry, topic or incident file does."""
        self._require_folder()
        found = [
            (p.parent.name, p.name, s.st_mtime_ns, s.st_size)
            for folder in ("items", "topics", "incidents")
            for p in (self.path / folder).glob("*.json")
            if (s := _stat(p))
        ]
        return f"{self.path}:{hashlib.sha256(repr(sorted(found)).encode()).hexdigest()}"

    # Files

    def _read_all(self, shape: type[Shared]) -> list[Shared]:
        """The newest copy of each record."""
        best = {id: max(copies, key=_newest) for id, copies in self._by_id(shape).items()}
        return list(_without_loops(best).values()) if shape is not Brief else list(best.values())

    def _by_id(self, shape: type[Shared]) -> dict[str, list[Shared]]:
        """Every copy of each record. Files that are still syncing are left out."""
        self._require_folder()
        found: dict[str, list[Shared]] = {}
        for path in (self.path / FOLDERS[shape]).glob("*.json"):
            if record := _read(path, shape):
                found.setdefault(record.id, []).append(record)
        return found

    def _write_entry(self, entry: Entry) -> None:
        self._write(self.path / "items" / f"{entry.id}.json", entry.model_dump_json(indent=2))

    def _require_folder(self) -> None:
        if not (self.path / "items").is_dir():
            raise FolderUnavailable(f"The shared folder is not available: {self.path}")

    def _write(self, path: Path, content: str | bytes) -> None:
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        try:
            temporary.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
            files.replace(temporary, path)
        except OSError as e:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
            raise self._not_written(e) from e

    def _not_written(self, e: OSError) -> FolderUnavailable:
        in_use = " A file may be open in another program." if isinstance(e, PermissionError) else ""
        return FolderUnavailable(f"Could not write to the shared folder: {self.path}.{in_use}")


def _read(path: Path, shape: type[Entry] | type[Shared]) -> Entry | Shared | None:
    try:
        return shape.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError, UnicodeDecodeError):
        return None


def _next(current: Record, changed: Record) -> Record:
    return changed.model_copy(update={"revision": current.revision + 1, "updated_at": _now()})


def _without_loops(records: dict[str, Shared]) -> dict[str, Shared]:
    """Two computers may have merged the same two records into each other. Then every computer keeps the same one."""
    healed = dict(records)
    for start in records:
        path = [start]
        while (into := healed[path[-1]].merged_into) in healed and into not in path:
            path.append(into)
        if into in path:
            winner = min(path[path.index(into) :])
            healed[winner] = healed[winner].model_copy(update={"status": "active", "merged_into": None})
    return healed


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


def _others(record: Record, copies: list[Record]) -> list[Record]:
    """The copies that say something else."""
    others: list[Record] = []
    for copy in copies:
        if not any(_same(copy, known) for known in (record, *others)):
            others.append(copy)
    return others


def _same(one: Record, other: Record) -> bool:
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
