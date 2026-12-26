"""Files to take out of the app."""

import csv
import io
import json

from .models import Entry, Topic

CATEGORY = "Attack types"
COLUMNS = (
    "Title", "Kind", "Publisher", "Published", "Added", "Topics", "Organizations", "Sectors", "Attack types",
    "Audience", "Grade levels", "Tags", "Overview", "Key facts", "Lessons", "Notes", "Link", "Id",
)  # fmt: skip


def entries_csv(entries: list[Entry], topics: dict[str, Topic], category: str = CATEGORY) -> bytes:
    output = io.StringIO()
    rows = [_row(e, topics) for e in entries]
    writer = csv.DictWriter(output, COLUMNS)
    # Other disciplines have a name of their own for this column.
    writer.writerow({c: _cell(category) if c == CATEGORY else c for c in COLUMNS})
    writer.writerows({k: _cell(v) for k, v in row.items()} for row in rows)
    return output.getvalue().encode("utf-8-sig")  # the mark at the start tells Excel how to read accents


def entries_json(entries: list[Entry], topics: dict[str, Topic]) -> bytes:
    hidden = {"drafts", "topic_ids", "format_version", "incident_suggestions", "not_same_event", "deleted"}
    records = [e.model_dump(mode="json", exclude=hidden) | {"topics": topic_names(e, topics)} for e in entries]
    return json.dumps(records, ensure_ascii=False, indent=2).encode("utf-8")


def topic_names(entry: Entry, topics: dict[str, Topic]) -> list[str]:
    return list(dict.fromkeys(topics[t].name for t in entry.topic_ids if t in topics))


def _row(e: Entry, topics: dict[str, Topic]) -> dict:
    values = (
        e.title,
        e.kind,
        e.publisher,
        e.published_on,
        e.created_at.astimezone().date(),
        topic_names(e, topics),
        e.organizations,
        e.sectors,
        e.attack_types,
        e.audience,
        e.grade_levels,
        e.tags,
        e.summary.overview,
        [f.statement for f in e.summary.key_facts],
        e.summary.lessons,
        e.user_notes,
        e.url,
        e.id,
    )
    return dict(zip(COLUMNS, values, strict=True))


def _cell(value) -> str:
    text = "; ".join(value) if isinstance(value, list) else str(value if value is not None else "")
    # A spreadsheet would run a cell that starts like this as a formula.
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text
