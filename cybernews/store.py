"""The shared folder: the only permanent record of the collection."""

import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from .models import FORMAT_VERSION, Entry, Topic, new_id

FolderState = Literal["missing", "not_writable", "empty", "collection", "other_files"]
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

    def update(self, entry: Entry) -> Entry:
        if entry.format_version > FORMAT_VERSION:
            raise NewerFormat("This entry was written by a newer version of the app.")
        current = self.load(entry.id)
        if current.revision != entry.revision:
            raise RevisionConflict(current)
        updated = entry.model_copy(update={"revision": entry.revision + 1, "updated_at": _now()})
        self._write_entry(updated)
        return updated

    def load(self, id: str) -> Entry:
        self._require_folder()
        copies = [e for p in (self.path / "items").glob(f"{id}*.json") if (e := _read_entry(p)) and e.id == id]
        if not copies:
            raise KeyError(id)
        return max(copies, key=_newest)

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
                problems.append(Problem(path, "conflict_copy", f"Another copy of entry {entry.id}."))
            if entry.id not in best or _newest(entry) > _newest(best[entry.id]):
                best[entry.id] = entry
        return ScanResult(list(best.values()), problems)

    # Topics

    def topics(self) -> list[Topic]:
        self._require_folder()
        best: dict[str, Topic] = {}
        for path in (self.path / "topics").glob("*.json"):
            try:
                topic = Topic.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValidationError, UnicodeDecodeError):
                continue
            if topic.id not in best or _newest(topic) > _newest(best[topic.id]):
                best[topic.id] = topic
        return sorted(best.values(), key=lambda t: t.name.lower())

    def save_topic(self, topic: Topic) -> None:
        self._write(self.path / "topics" / f"{topic.id}.json", topic.model_dump_json(indent=2))

    def suggest_topic(self, name: str) -> Topic:
        name = " ".join(name.split())
        for topic in self.topics():
            if topic.name.lower() == name.lower():
                return self.resolve_topic(topic.id)
        topic = Topic(id=new_id(), name=name, status="suggested", updated_at=_now())
        self.save_topic(topic)
        return topic

    def resolve_topic(self, id: str) -> Topic:
        return self.resolved_topics()[id]

    def resolved_topics(self) -> dict[str, Topic]:
        """Every topic id, with the topic it now stands for."""
        topics = {t.id: t for t in self.topics()}
        resolved = {}
        for id, topic in topics.items():
            seen = {id}
            while topic.merged_into in topics and topic.merged_into not in seen:
                topic = topics[topic.merged_into]
                seen.add(topic.id)
            resolved[id] = topic
        return resolved

    def fingerprint(self) -> str:
        """Changes whenever an entry or topic file does."""
        self._require_folder()
        files = [
            (p.parent.name, p.name, s.st_mtime_ns, s.st_size)
            for folder in ("items", "topics")
            for p in (self.path / folder).glob("*.json")
            if (s := _stat(p))
        ]
        return f"{self.path}:{hashlib.sha256(repr(sorted(files)).encode()).hexdigest()}"

    # Files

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


def _starter_id(name: str) -> str:
    """The same on every machine, in case two people set up one folder before it has synced."""
    return "starter-" + name.lower().replace(" ", "-")


def _stat(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def _newest(record: Entry | Topic) -> tuple[int, datetime]:
    return record.revision, record.updated_at


def _now() -> datetime:
    return datetime.now(timezone.utc)
