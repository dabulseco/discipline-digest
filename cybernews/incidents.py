"""Which entries report the same real-world event."""

import logging
import re
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, field_validator

from . import prompts
from .llm import LLM, BadModelOutput, find_models
from .models import Entry, Incident, new_id
from .pipeline import limits, unwrap
from .settings import Settings
from .store import RevisionConflict, Store

log = logging.getLogger("cybernews")
MOST_DAYS_APART = 60
MOST_CANDIDATES = 5


class Answer(BaseModel):
    number: int
    victim: str | None = None
    same_event: Literal["yes", "no", "unsure"]

    @field_validator("same_event", mode="before")
    @classmethod
    def _otherwise_unsure(cls, value):
        value = str(value).strip().lower()
        return value if value in ("yes", "no") else "unsure"

    def verdict(self) -> str:
        """Models tend to say yes when a report does not name the victim, so code does not accept that."""
        named = self.victim and not re.search(r"\b(unknown|unnamed|unspecified|not named|none|null|n/a)\b", self.victim, re.I)
        return "unsure" if self.same_event == "yes" and not named else self.same_event


class Answers(BaseModel):
    answers: list[Answer]


def _days_apart(one: Entry, other: Entry) -> int | None:
    return abs((one.published_on - other.published_on).days) if one.published_on and other.published_on else None


def possible(entry: Entry, entries: list[Entry]) -> list[Entry]:
    """The entries that could report the same event."""
    return [
        other
        for other in entries
        if other.id != entry.id
        and not other.deleted
        and other.kind == "news"
        and (other.incident_id or "incident_id" not in other.edited_fields)  # otherwise a person took it out of an event
        and other.id not in entry.not_same_event
        and entry.id not in other.not_same_event
        and (_days_apart(entry, other) or 0) <= MOST_DAYS_APART
    ]


def candidates(entry: Entry, entries: list[Entry], related_ids: list[str]) -> list[Entry]:
    """News entries worth asking about, likeliest first. Being alike is a reason to ask, never an answer."""
    organizations = {o.casefold() for o in entry.organizations}
    found = []
    for other in possible(entry, entries):
        days = _days_apart(entry, other)
        shared = bool(organizations & {o.casefold() for o in other.organizations})
        if shared or other.id in related_ids:
            likeliness = shared + (other.id in related_ids)
            found.append((-likeliness, MOST_DAYS_APART if days is None else days, other))
    return [other for _, _, other in sorted(found, key=lambda f: f[:2])[:MOST_CANDIDATES]]


def file_entry(
    entry: Entry, store: Store, llm: LLM, settings: Settings, related_ids: list[str], among: list[Entry] | None = None
) -> bool:
    """Ask the primary model whether earlier entries report the same event. True if any entry changed."""
    if entry.kind != "news" or entry.incident_id or "incident_id" in entry.edited_fields:
        return False
    others = candidates(entry, store.scan().entries if among is None else among, related_ids)
    if not others:
        return False
    model = find_models(llm, [settings.primary_model])[settings.primary_model]
    num_ctx, room = limits(model)
    each = room // (len(others) + 1) - 100
    reports = [f"<report number=\"{n}\">\n{_describe(o)[:each]}\n</report>" for n, o in enumerate(others, 1)]
    user = "\n".join([f"<new>\n{_describe(entry)[:each]}\n</new>", *reports])
    try:
        reply = llm.chat_json(model.name, prompts.SAME_EVENT, user, Answers, num_ctx)
    except BadModelOutput as e:
        log.warning("Could not check for reports of the same event: %s", type(e).__name__)
        return False
    answers = {a.number: a.verdict() for a in reply.answers}
    # A person may have decided something while the model was thinking. That always wins.
    asked = [o.id for o in others]
    current = {e.id: e for e in store.scan().entries if e.id in (entry.id, *asked)}
    entry = current.get(entry.id)
    if entry is None or entry.deleted or entry.incident_id or "incident_id" in entry.edited_fields:
        return True
    allowed = {o.id for o in candidates(entry, list(current.values()), asked)}
    verdicts = {id: answers.get(n) for n, id in enumerate(asked, 1) if id in allowed}
    same = [current[id] for id, verdict in verdicts.items() if verdict == "yes"]
    unsure = [id for id, verdict in verdicts.items() if verdict == "unsure"]
    incidents = store.resolved_incidents()
    if len({incidents[o.incident_id].id for o in same if o.incident_id in incidents}) > 1:
        unsure, same = [*(o.id for o in same), *unsure], []  # only a person may join two events
    for other in same:
        join(store, entry.id, other.id)
    if unsure:
        _change(store, entry.id, lambda e: {"incident_suggestions": list(dict.fromkeys([*e.incident_suggestions, *unsure]))})
    return bool(same or unsure)


def join(store: Store, id: str, other_id: str) -> None:
    pair = store.load(id), store.load(other_id)
    incidents = store.resolved_incidents()
    first, second = (incidents.get(e.incident_id) for e in pair)
    if first and second and first.id != second.id:
        store.merge_incident(second.id, first.id)
    incident = first or second
    if incident is None:
        earlier = min(pair, key=lambda e: (e.published_on or e.created_at.date(), e.created_at))
        incident = Incident(id=new_id(), name=earlier.title, updated_at=_now())
        store.save_incident(incident)
    for entry, other in (pair, pair[::-1]):
        _change(
            store,
            entry.id,
            lambda e, other=other: {
                "incident_id": incident.id,
                "incident_suggestions": [i for i in e.incident_suggestions if i != other.id],
                "not_same_event": [i for i in e.not_same_event if i != other.id],
                "edited_fields": [f for f in e.edited_fields if f != "incident_id"],
            },
        )


def split(store: Store, id: str) -> None:
    """Take an entry out of its event. It is not grouped again unless a person does it."""
    _change(
        store,
        id,
        lambda e: {"incident_id": None, "edited_fields": list(dict.fromkeys([*e.edited_fields, "incident_id"]))},
    )


def dismiss(store: Store, id: str, other_id: str) -> None:
    for one, other in ((id, other_id), (other_id, id)):
        _change(
            store,
            one,
            lambda e, other=other: {
                "incident_suggestions": [i for i in e.incident_suggestions if i != other],
                "not_same_event": list(dict.fromkeys([*e.not_same_event, other])),
            },
        )


def _change(store: Store, id: str, changes: Callable[[Entry], dict]) -> None:
    for attempt in range(3):  # someone may be editing the entry
        entry = store.load(id)
        update = changes(entry)
        if all(getattr(entry, field) == value for field, value in update.items()):
            return
        try:
            store.update(entry.model_copy(update=update))
            return
        except RevisionConflict:
            if attempt == 2:
                raise


def _describe(entry: Entry) -> str:
    facts = "\n".join(f"- {f.statement}" for f in entry.summary.key_facts)
    return unwrap(
        f"Title: {' '.join(entry.title.split())}\nPublished: {entry.published_on or 'unknown'}\n"
        f"Organizations: {', '.join(entry.organizations) or 'unknown'}\n{entry.summary.overview}\n{facts}"
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)
