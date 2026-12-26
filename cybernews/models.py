"""Data shapes shared by every part of the app."""

import secrets
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

FORMAT_VERSION = 1

Kind = Literal["news", "report", "guidance", "standard", "other"]


def new_id(today: date | None = None) -> str:
    return f"{(today or date.today()).isoformat()}-{secrets.token_hex(4)}"


class KeyFact(BaseModel):
    statement: str
    passage: str
    page: int | None = None
    passage_found: bool = False


class Summary(BaseModel):
    overview: str
    key_facts: list[KeyFact] = Field(default_factory=list)
    lessons: list[str] = Field(default_factory=list)
    disagreements: list[str] = Field(default_factory=list)


class Extraction(BaseModel):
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


class Draft(BaseModel):
    model: str
    is_cloud: bool
    created_at: datetime
    status: Literal["ok", "failed"]
    output: Extraction | None = None
    error: str | None = None


class Entry(BaseModel):
    id: str
    format_version: int = FORMAT_VERSION
    revision: int = 1
    created_at: datetime
    updated_at: datetime
    deleted: bool = False

    kind: Kind
    title: str
    url: str | None = None
    canonical_url: str | None = None
    publisher: str | None = None
    published_on: date | None = None
    retrieved_at: datetime
    origin: str

    topic_ids: list[str] = Field(default_factory=list)
    incident_id: str | None = None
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


class Topic(BaseModel):
    id: str
    name: str
    description: str = ""
    status: Literal["active", "suggested", "merged"] = "active"
    merged_into: str | None = None
    revision: int = 1
    updated_at: datetime
