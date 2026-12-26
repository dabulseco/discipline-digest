"""Files to take out of the app."""

import csv
import io
import json
import re

from .models import Brief, Entry, Topic

BRIEF_NOTICE = "Briefs are written by AI and can be wrong. Check each point against its sources before you use it."
SECTION_TITLES = {
    "what_happened": "What happened",
    "patterns": "Patterns",
    "changes_over_time": "What changed over time",
    "source_disagreements": "Where sources disagree",
    "gaps": "Gaps in the collection",
    "learning_standards": "Related learning standards",
}

COLUMNS = (
    "Title", "Kind", "Publisher", "Published", "Added", "Topics", "Organizations", "Sectors", "Attack types",
    "Audience", "Grade levels", "Tags", "Overview", "Key facts", "Lessons", "Notes", "Link", "Id",
)  # fmt: skip


def entries_csv(entries: list[Entry], topics: dict[str, Topic]) -> bytes:
    output = io.StringIO()
    rows = [_row(e, topics) for e in entries]
    writer = csv.DictWriter(output, COLUMNS)
    writer.writeheader()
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


def brief_markdown(brief: Brief) -> str:
    lines = [f"# {_text(brief.title)}", "", f"{brief.created_at.astimezone().date()}, version {brief.version}", ""]
    if brief.question and brief.question != brief.title:
        lines += [f"Question: {_text(brief.question)}", ""]
    lines += [f"*{BRIEF_NOTICE}*", ""]
    for name, title in SECTION_TITLES.items():
        if points := brief.sections.get(name):
            lines += [f"## {title}", ""]
            for point in points:
                cites = "".join(f"[{n}]" for n in point.cites)
                flags = "".join(f" **(Check: {_text(p)})**" for p in point.problems)
                lines.append(f"- {_text(point.text)}{' ' + cites if cites else ''}{flags}")
            lines.append("")
    lines += ["## Sources", ""]
    for s in brief.sources:
        title = _text(s.title)
        if s.url and re.fullmatch(r"https?://[^\s<>]+", s.url, re.IGNORECASE):
            title = f"[{title}](<{s.url}>)"
        lines.append(f"{s.number}. {_text(s.publisher or 'Unknown publisher')}, {s.published_on or 'date unknown'}. {title}")
    return "\n".join([*lines, ""])


def _text(text: str) -> str:
    """Web text as plain words: no HTML, links, images, headings or lists."""
    text = re.sub(r"([\\`*_\[\]<>@])", r"\\\1", " ".join(text.split()))
    # Many programs turn a bare address into a link, unless it is written like this.
    text = re.sub(r"(?i)(?<=www)\.|:(?=//)", r"\\\g<0>", text)
    text = re.sub(r"^(?=[~=-]{2})", r"\\", text)
    return re.sub(r"^(\d*)([#+.)-])(?=\s|#|$)", r"\1\\\2", text)
