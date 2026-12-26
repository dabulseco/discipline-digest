"""Data shapes shared by every part of the app."""

import secrets
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

FORMAT_VERSION = 1

Kind = Literal["news", "report", "guidance", "standard", "other"]
KINDS = ("news", "report", "guidance", "standard", "other")
# A time without a zone, perhaps from a file edited by hand, is read as UTC.
Moment = Annotated[datetime, AfterValidator(lambda t: t if t.tzinfo else t.replace(tzinfo=timezone.utc))]


class Tidy(BaseModel):
    """Accepts null where a model should have sent an empty value."""

    @model_validator(mode="before")
    @classmethod
    def _drop_nulls(cls, data):
        return {k: v for k, v in data.items() if v is not None} if isinstance(data, dict) else data


def new_id(today: date | None = None) -> str:
    return f"{(today or date.today()).isoformat()}-{secrets.token_hex(4)}"


class KeyFact(Tidy):
    statement: str
    passage: str = ""
    # Worked out by code, so models are not asked for these.
    page: SkipJsonSchema[int | None] = None
    passage_found: SkipJsonSchema[bool] = False


class Summary(Tidy):
    overview: str
    # Asked of models, not enforced: some drafts otherwise stop after a single fact.
    key_facts: list[KeyFact] = Field(default_factory=list, json_schema_extra={"minItems": 3})
    lessons: list[str] = Field(default_factory=list)
    disagreements: list[str] = Field(default_factory=list)


class Extraction(Tidy):
    """The form that every model fills in."""

    title: str
    kind: Kind
    publisher: str | None = None
    published_on: date | None = None
    organizations: list[str] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    attack_types: list[str] = Field(default_factory=list)
    audience: list[str] = Field(default_factory=list)
    grade_levels: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    suggested_topic: str | None = None
    summary: Summary

    @field_validator("kind", mode="before")
    @classmethod
    def _known_kind(cls, value):
        value = str(value).strip().lower()
        return value if value in KINDS else "other"

    @field_validator("published_on", mode="before")
    @classmethod
    def _full_date_or_unknown(cls, value):
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None

    @field_validator("publisher", "suggested_topic")
    @classmethod
    def _blank_is_unknown(cls, value):
        return (value or "").strip() or None


class Draft(BaseModel):
    model: str
    is_cloud: bool
    created_at: Moment
    status: Literal["ok", "failed"]
    output: Extraction | None = None
    error: str | None = None


class Entry(BaseModel):
    id: str
    format_version: int = FORMAT_VERSION
    revision: int = 1
    created_at: Moment
    updated_at: Moment
    deleted: bool = False

    kind: Kind
    title: str
    url: str | None = None
    canonical_url: str | None = None
    publisher: str | None = None
    published_on: date | None = None
    retrieved_at: Moment
    origin: str

    topic_ids: list[str] = Field(default_factory=list)
    incident_id: str | None = None
    incident_suggestions: list[str] = Field(default_factory=list)  # entries that may be about the same event
    not_same_event: list[str] = Field(default_factory=list)  # entries that a person said are not
    tags: list[str] = Field(default_factory=list)
    organizations: list[str] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    attack_types: list[str] = Field(default_factory=list)
    audience: list[str] = Field(default_factory=list)
    grade_levels: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)

    summary: Summary
    drafts: list[Draft] = Field(default_factory=list)
    primary_model: str
    from_page: list[str] | None = None  # details that the web page itself states; None if that was not recorded
    user_notes: str = ""
    edited_fields: list[str] = Field(default_factory=list)


class Incident(BaseModel):
    """One real-world event that several entries report."""

    id: str
    name: str
    status: Literal["active", "merged"] = "active"
    merged_into: str | None = None
    revision: int = 1
    updated_at: Moment


SECTIONS = ("what_happened", "patterns", "changes_over_time", "reports_and_guidance", "source_disagreements", "gaps", "learning_standards")


class BriefPoint(BaseModel):
    text: str
    cites: list[int] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)  # found by code, not by a model


class BriefSource(BaseModel):
    """A copy of what the brief relied on, which stays the same if the entry changes."""

    number: int
    entry_id: str
    event: int | None  # reports of one event share a number
    title: str
    kind: Kind
    publisher: str | None
    published_on: date | None
    url: str | None
    overview: str
    facts: list[KeyFact]
    grade_levels: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)


class Profile(BaseModel):
    """What a collection is about. One without a profile is about cybersecurity."""

    subject: Annotated[str, AfterValidator(lambda s: " ".join(s.split()))] = Field(min_length=1, max_length=200)
    category_label: Annotated[str, AfterValidator(lambda s: " ".join(s.split()))] = Field("Category", min_length=1, max_length=50)


UNTITLED = "Selected entries"


class BriefRequest(BaseModel):
    id: str
    series_id: str  # the same for every version of one brief
    version: int = 1
    title: str  # until the brief is written: what was typed, the question, the topic, or UNTITLED
    own_title: bool | None = None  # typed by the user, so kept; None in briefs from before this was recorded
    question: str | None = None
    topic_id: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    entry_ids: list[str]
    excluded_ids: list[str] = Field(default_factory=list)  # offered, but not wanted
    primary_only: bool = False
    asked_at: Moment | None = None


class Brief(BriefRequest):
    format_version: int = FORMAT_VERSION
    created_at: Moment
    executive_summary: list[BriefPoint] = Field(default_factory=list)  # the sentences of one paragraph
    sections: dict[str, list[BriefPoint]]
    sources: list[BriefSource]
    draft_models: list[str]
    failed_models: list[str]
    primary_model: str
    read_in_groups: bool
    shortened: list[int] = Field(default_factory=list)  # sources too long to be read whole
    points_left_out: bool = False  # some draft points did not fit when the drafts were combined


class Topic(BaseModel):
    id: str
    name: str
    description: str = ""
    status: Literal["active", "suggested", "merged"] = "active"
    merged_into: str | None = None
    revision: int = 1
    updated_at: Moment
