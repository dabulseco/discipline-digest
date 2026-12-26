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


class Topic(BaseModel):
    id: str
    name: str
    description: str = ""
    status: Literal["active", "suggested", "merged"] = "active"
    merged_into: str | None = None
    revision: int = 1
    updated_at: Moment
