"""Changes that a person makes to an entry."""

from typing import Any

from .models import Entry

EDITABLE = (
    "title",
    "kind",
    "publisher",
    "published_on",
    "topic_ids",
    "tags",
    "organizations",
    "sectors",
    "attack_types",
    "audience",
    "grade_levels",
    "skills",
    "summary.overview",
    "summary.key_facts",
    "summary.lessons",
    "user_notes",
)


def get(entry: Entry, field: str) -> Any:
    owner, _, name = field.rpartition(".")
    return getattr(entry.summary if owner else entry, name)


def with_values(entry: Entry, values: dict[str, Any]) -> Entry:
    data = entry.model_dump()
    for field, value in values.items():
        owner, _, name = field.rpartition(".")
        (data["summary"] if owner else data)[name] = value
    return Entry.model_validate(data)


def apply_edits(entry: Entry, changes: dict[str, Any]) -> Entry:
    """A changed copy that remembers which fields a person changed, so that reading it again leaves them alone."""
    if unknown := set(changes) - set(EDITABLE):
        raise ValueError(f"These cannot be edited: {', '.join(sorted(unknown))}")
    edited = with_values(entry, changes)
    changed = {f for f in changes if f != "user_notes" and get(edited, f) != get(entry, f)}
    others = [f for f in entry.edited_fields if f not in EDITABLE]
    edited.edited_fields = [f for f in EDITABLE if f in changed or f in entry.edited_fields] + others
    return edited


def differences(mine: Entry, theirs: Entry) -> list[tuple[str, Any, Any]]:
    return [(f, a, b) for f in EDITABLE if (a := get(mine, f)) != (b := get(theirs, f))]


def replace_reading(current: Entry, new: Entry) -> Entry:
    """The current entry with what a new reading found, except in fields that a person changed."""
    fields = [f for f in EDITABLE if f not in current.edited_fields and f != "user_notes"]
    fields += ["summary.disagreements", "drafts", "primary_model", "retrieved_at", "from_page"]
    return with_values(current, {f: get(new, f) for f in fields})
