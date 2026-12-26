"""Briefs that combine many entries, with checks that do not rely on a model."""

import logging
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Literal

from pydantic import Field

from . import prompts
from .index import Filters, Index, Row
from .llm import LLM, BadModelOutput, ModelInfo, PromptTooLong, find_models
from .models import SECTIONS, UNTITLED, Brief, BriefPoint, BriefRequest, BriefSource, Entry, Tidy
from .pipeline import SMALLEST_PART, MergeFailed, NotEnoughDrafts, limits, shrinking, unwrap
from .settings import Settings

log = logging.getLogger("cybernews")
MOST_PROPOSED = 30
TICKED = 10
LONGEST_TITLE = 100
# Words that say nothing about the subject of a question.
COMMON = set(
    "a about all an and any are as at be been by can did do does for from had has have how in into is it its most of on "
    "or that the their them these they this those to was were what when where which who why will with".split()
)
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
MONTHS = "January February March April May June July August September October November December".split()
DATE = re.compile(rf"\b(?:(\d{{1,2}})\s+)?({'|'.join(MONTHS)})\s+(?:(\d{{1,2}}),?\s+)?(\d{{4}})\b")
MARKS = re.compile(r"\s*\[(\d+(?:\s*,\s*\d+)*)\]")

MENTIONS = re.compile(r"\b(?:entry|entries|sources?)\s+(\d+(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+)\d+)*)\b", re.IGNORECASE)


class PointForm(Tidy):
    text: str
    sources: list[int] = Field(default_factory=list)


class BriefForm(Tidy):
    """The form that every model fills in."""

    what_happened: list[PointForm] = Field(default_factory=list)
    patterns: list[PointForm] = Field(default_factory=list)
    changes_over_time: list[PointForm] = Field(default_factory=list)
    reports_and_guidance: list[PointForm] = Field(default_factory=list)
    source_disagreements: list[PointForm] = Field(default_factory=list)
    gaps: list[PointForm] = Field(default_factory=list)
    learning_standards: list[PointForm] = Field(default_factory=list)


class SentenceForm(PointForm):
    points: list[int] = Field(default_factory=list)  # the points of the brief that support it


class AddedPoint(PointForm):
    section: str = "what_happened"


class SummaryForm(Tidy):
    title: str = ""
    added_points: list[AddedPoint] = Field(default_factory=list)  # what the summary needs and the brief did not have
    sentences: list[SentenceForm] = Field(default_factory=list)


# Choosing entries


@dataclass(frozen=True)
class Proposal:
    row: Row
    ticked: bool
    is_new: bool = False  # added since the previous brief
    is_late: bool = False  # was there already, but not offered then


def propose(
    index: Index,
    settings: Settings,
    question: str | None,
    topic_id: str | None,
    date_from: date | None,
    date_to: date | None,
    vector: list[float] | None,
    previous: Brief | None = None,
) -> list[Proposal]:
    """Entries for a brief, best first. With a previous brief, its choices are kept and other matches are marked."""
    filters = Filters(topic_ids=[topic_id] if topic_id else [], date_from=date_from, date_to=date_to)
    if question:
        rows, ticked = _matches(index, settings, question, vector, filters), TICKED
    elif not topic_id:  # picked by hand, so there is no search to repeat
        rows, ticked = [], 0
    else:
        rows = index.search(filters=filters, sort="published")
        ticked = len(rows)
    if previous is None:
        return [Proposal(r, n < ticked) for n, r in enumerate(rows)]
    chosen, seen = set(previous.entry_ids), {*previous.entry_ids, *previous.excluded_ids}
    listed = {r.id for r in rows}
    rows += [r for r in index.search() if r.id in chosen and r.id not in listed]
    asked = previous.asked_at or previous.created_at

    def again(row: Row) -> Proposal:
        if row.id in seen:
            return Proposal(row, row.id in chosen)
        is_new = row.created_at > asked
        # An older one was put in the topic since, or is only further down the results of a question.
        return Proposal(row, is_new or not question, is_new, not is_new)

    return [again(r) for r in rows]


def _matches(index: Index, settings: Settings, question: str, vector: list[float] | None, filters: Filters) -> list[Row]:
    words = " ".join(w for w in re.findall(r"[\w'-]+", question) if w.lower() not in COMMON)
    rankings = [index.search(words, filters, "relevance", any_word=True)[:MOST_PROPOSED]] if words else []
    if vector and settings.embedding_model:
        rankings.append(index.related(vector, settings.embedding_model, filters, MOST_PROPOSED))
    scores: dict[str, float] = {}
    rows: dict[str, Row] = {}
    for ranking in rankings:
        for rank, row in enumerate(ranking, 1):
            rows[row.id] = row
            scores[row.id] = scores.get(row.id, 0) + 1 / (60 + rank)
    return sorted(rows.values(), key=lambda r: scores[r.id], reverse=True)[:MOST_PROPOSED]


# Writing


@dataclass(frozen=True)
class Reading:
    """One model's draft, and how it had to read the entries."""

    form: BriefForm
    in_groups: bool
    shortened: set[int]
    points_left_out: bool


def write(
    llm: LLM, settings: Settings, request: BriefRequest, entries: list[Entry], on_state: Callable[[str], None]
) -> Brief:
    """Entries of one event must already have the same incident_id."""
    sources = number_sources(entries)
    names = [settings.primary_model] if request.primary_only else settings.draft_models
    models = find_models(llm, [*names, settings.primary_model])
    subject = f"The brief is about: {unwrap(request.question or request.title)}"
    if not request.question and request.title == UNTITLED:
        subject = "The brief is about what the entries below have to say together."

    def draft(name: str) -> Reading | str:
        try:
            return _read_all(llm, models[name], subject, sources)
        except BadModelOutput as e:
            return str(e)

    on_state("summarizing")
    with ThreadPoolExecutor(max_workers=len(names) if settings.run_together else 1) as pool:
        drafts = list(pool.map(draft, names))
    readings = [d for d in drafts if isinstance(d, Reading)]
    if len(readings) < min(2, len(names)):
        raise NotEnoughDrafts([], [d for d in drafts if isinstance(d, str)])

    good = [r.form for r in readings]
    final, left_out = good[0], any(r.points_left_out for r in readings)
    if not request.primary_only:
        on_state("merging")
        try:
            final, cut = _merge(llm, models[settings.primary_model], subject, good, sources)
        except BadModelOutput as e:
            raise MergeFailed([], str(e)) from e
        left_out = left_out or cut

    sections = {
        name: [BriefPoint(text=p.text, cites=p.sources) for p in getattr(final, name) if p.text.strip()]
        for name in SECTIONS
    }
    check_points(sections, sources)
    title, summary = "", []
    if any(sections.values()):
        title, summary = _summarize(llm, models[settings.primary_model], subject, sections, sources, bool(request.own_title))
    return Brief(
        **request.model_dump() | {"title": request.title if request.own_title else title or request.title},
        created_at=datetime.now(timezone.utc),
        executive_summary=summary,
        sections=sections,
        sources=sources,
        draft_models=names,
        failed_models=[n for n, d in zip(names, drafts) if isinstance(d, str)],
        primary_model=settings.primary_model,
        read_in_groups=any(r.in_groups for r in readings),
        shortened=sorted({n for r in readings for n in r.shortened}),
        points_left_out=left_out,
    )


def number_sources(entries: list[Entry]) -> list[BriefSource]:
    """Reports of one event are numbered together, in order of date. Standards come last and belong to no event."""

    def day(entry: Entry) -> date:
        return entry.published_on or entry.created_at.date()

    events: dict[str, list[Entry]] = {}
    others = []
    for entry in sorted(entries, key=lambda e: (day(e), e.id)):
        if entry.kind != "standard" and (entry.incident_id or entry.kind == "news"):
            events.setdefault(entry.incident_id or entry.id, []).append(entry)
        else:
            others.append(entry)
    others.sort(key=lambda e: e.kind == "standard")
    ordered = [(n, e) for n, event in enumerate(events.values(), 1) for e in event] + [(None, e) for e in others]
    return [
        BriefSource(
            number=number,
            entry_id=e.id,
            event=event,
            title=e.title,
            kind=e.kind,
            publisher=e.publisher,
            published_on=e.published_on,
            url=e.url,
            overview=e.summary.overview,
            facts=e.summary.key_facts,
            grade_levels=e.grade_levels,
            skills=e.skills,
        )
        for number, (event, e) in enumerate(ordered, 1)
    ]


def _read_all(llm: LLM, model: ModelInfo, subject: str, sources: list[BriefSource]) -> Reading:
    """Every entry is read. Only one that is too long by itself is shortened."""
    num_ctx, room = limits(model)
    room -= len(subject) + 1
    waiting = [(group, room) for group in _groups(sources, room)]
    notes, shortened, left_out = [], set(), False
    while waiting:
        group, most = waiting.pop(0)
        if len(group) == 1 and len(_as_text(group)) > most:
            group = [_shorten(group[0], most)]
            shortened.add(group[0].number)
        text = _as_text(group)
        try:
            notes.append(llm.chat_json(model.name, prompts.brief_draft(), f"{subject}\n{text}", BriefForm, num_ctx))
        except PromptTooLong:
            if len(text) <= SMALLEST_PART:
                raise
            half = len(text) // 2
            waiting[:0] = [(part, half) for part in _groups(group, half)]
    grouped = len(notes) > 1
    while len(notes) > 1:
        batch, notes = notes[:4], notes[4:]

        def combine(room: int) -> tuple[BriefForm, bool]:
            text, cut = _forms(batch, room)
            return llm.chat_json(model.name, prompts.brief_combine(), f"{subject}\n{text}", BriefForm, num_ctx), cut

        combined, cut = shrinking(room, combine)
        notes.append(combined)
        left_out = left_out or cut
    return Reading(notes[0], grouped, shortened, left_out)


def _shorten(source: BriefSource, room: int) -> BriefSource:
    """Leave out whole facts, the last ones first, and only then the end of the overview."""
    source = source.model_copy(update={"facts": list(source.facts)})
    while source.facts and len(_as_text([source])) > room:
        source.facts.pop()
    if len(_as_text([source])) > room:
        source.skills, source.grade_levels = [], []
    if (excess := len(_as_text([source])) - room) > 0:
        source.overview = source.overview[: max(len(source.overview) - excess, 0)]
    return source


def _merge(
    llm: LLM, model: ModelInfo, subject: str, drafts: list[BriefForm], sources: list[BriefSource]
) -> tuple[BriefForm, bool]:
    """The combined brief, and whether any draft points had to be left out."""
    num_ctx, room = limits(model)

    def attempt(room: int) -> tuple[BriefForm, bool]:
        notes, cut = _forms(drafts, room * 2 // 3)
        user = f"{subject}\n{notes}\n{_as_text(_fitting(sources, drafts, room - len(notes)))}"
        return llm.chat_json(model.name, prompts.brief_merge(), user, BriefForm, num_ctx), cut

    return shrinking(room - len(subject) - 2, attempt)


def _summarize(
    llm: LLM,
    model: ModelInfo,
    subject: str,
    sections: dict[str, list[BriefPoint]],
    sources: list[BriefSource],
    has_title: bool,
) -> tuple[str, list[BriefPoint]]:
    """The title and executive summary, written from the finished points so that they all agree.

    Points that the summary needs are added to the sections, and points that no sentence uses are set apart. Without a summary, the brief is still worth keeping.
    """
    num_ctx, room = limits(model)
    points = [p for name in SECTIONS for p in sections.get(name, [])]

    def ask(more: str = "") -> SummaryForm:
        def attempt(room: int) -> SummaryForm:
            text = _numbered(sections, room * 2 // 3)
            cited = [BriefForm(what_happened=[PointForm(text=p.text, sources=p.cites) for p in points])]
            user = f"{subject}\n{text}\n{_as_text(_fitting(sources, cited, room - len(text)))}{more}"
            return llm.chat_json(model.name, prompts.brief_summary(), user, SummaryForm, num_ctx)

        return shrinking(room - len(subject) - len(more) - 2, attempt)

    try:
        form = ask()
    except BadModelOutput as e:
        log.warning("Could not write an executive summary: %s", type(e).__name__)
        return "", []
    if wrong := _mismatches(form, points, has_title):
        listed = "\n".join(f"- {w}" for w in wrong)
        again = (
            f"\n<summary>\n{unwrap(form.model_dump_json())}\n</summary>\n{prompts.SUMMARY_PROBLEMS}\n{listed}\n"
            "Write the title and the whole summary again without these problems."
        )
        try:
            second = ask(again)
            if second.sentences and len(_mismatches(second, points, has_title)) < len(wrong):
                form = second
        except BadModelOutput as e:
            log.warning("Could not correct an executive summary: %s", type(e).__name__)

    known = {s.number: s for s in sources}
    added = [BriefPoint(text=p.text, cites=p.sources) for p in form.added_points]
    points = [*points, *added]
    new: dict[str, list[BriefPoint]] = {}
    for wanted, point in zip(form.added_points, added):
        if point.text.strip():
            new.setdefault(wanted.section if wanted.section in SECTIONS else "what_happened", []).append(point)
    check_points(new, sources)
    summary = []
    for sentence in form.sentences:
        if not sentence.text.strip():
            continue
        support = _support(sentence, points)
        point = BriefPoint(text=sentence.text, cites=sentence.sources)
        if not sentence.sources and not MARKS.search(sentence.text):
            point.cites = sorted({n for p in support for n in p.cites})
        _check("executive_summary", point, known)
        if not support:
            point.problems.append("No point below supports this")
        elif missing := _not_in(sentence.text, support):
            point.problems.append(f"Not in the points below: {'; '.join(missing)}")
        summary.append(point)
    if summary:
        for name, extra in new.items():
            for point in extra:
                _insert(point, sections.setdefault(name, []))
        used = [p for sentence in form.sentences if sentence.text.strip() for p in _support(sentence, points)]
        if apart := [p for p in points if p.text.strip() and not any(p is u for u in used)]:
            for name in SECTIONS:
                sections[name] = [p for p in sections.get(name, []) if not any(p is a for a in apart)]
            sections["other_points"] = apart
    title = _tidy_title(form.title)
    return ("" if _title_problem(title, form) else title), summary


def _insert(point: BriefPoint, among: list[BriefPoint]) -> None:
    """After the last point that shares a source with it, so that what is said about one event stays together."""
    place = next((n for n in range(len(among), 0, -1) if set(among[n - 1].cites) & set(point.cites)), len(among))
    among.insert(place, point)


def _numbered(sections: dict[str, list[BriefPoint]], room: int) -> str:
    """The points as text, numbered in the order in which the brief shows them. The last ones go if there is no room."""
    lines, number = [], 0
    for name in SECTIONS:
        for point in sections.get(name, []):
            number += 1
            cites = ", ".join(map(str, point.cites)) or "none"
            line = f'<point number="{number}" section="{name}" entries="{cites}">{unwrap(point.text)}</point>'
            if (room := room - len(line) - 1) < 0:
                return "\n".join(lines)
            lines.append(line)
    return "\n".join(lines)


def _support(sentence: SentenceForm, points: list[BriefPoint]) -> list[BriefPoint]:
    return [points[n - 1] for n in dict.fromkeys(sentence.points) if 1 <= n <= len(points) and points[n - 1].text.strip()]


def _not_in(text: str, points: list[BriefPoint]) -> list[str]:
    """Figures in a sentence that its points do not have."""
    given = {_digits(n) for p in points for n in NUMBER.findall(p.text)}
    found = [n.rstrip(",") for n in NUMBER.findall(MENTIONS.sub("", MARKS.sub("", text)))]
    return [n for n in dict.fromkeys(found) if _digits(n) not in given]


def _mismatches(form: SummaryForm, points: list[BriefPoint], has_title: bool) -> list[str]:
    """Where the title, the summary and the points do not belong together, in words that the model can act on."""
    problem = "" if has_title else _title_problem(_tidy_title(form.title), form)
    wrong, used = [problem] if problem else [], set()
    points = [*points, *(BriefPoint(text=p.text, cites=p.sources) for p in form.added_points)]
    fix = "Keep what it says, and name the points that support it or add a point."
    for number, sentence in enumerate(form.sentences, 1):
        if not sentence.text.strip():
            continue
        support = _support(sentence, points)
        used |= {id(p) for p in support}
        if not support:
            wrong.append(f"Sentence {number} names no point that supports it. {fix}")
        elif missing := _not_in(sentence.text, support):
            wrong.append(f"Sentence {number} has figures that are not in the points it names: {'; '.join(missing)}. {fix}")
    wrong += [f"Point {n} is not covered by any sentence. Give its number with the sentence it adds detail to, or cover it if none fits." for n, p in enumerate(points, 1) if p.text.strip() and id(p) not in used]
    return wrong


def _tidy_title(title: str) -> str:
    return " ".join(title.split()).strip(" .\"'\u201c\u201d")


def _title_problem(title: str, form: SummaryForm) -> str:
    if not title:
        return "The title is missing."
    if len(title) > LONGEST_TITLE:
        return "The title is too long."
    if missing := _not_in(title, [BriefPoint(text=s.text) for s in form.sentences]):
        return f"The title has figures that are not in the summary: {'; '.join(missing)}."
    return ""


def _fitting(sources: list[BriefSource], notes: list[BriefForm], room: int) -> list[BriefSource]:
    """As many entries as there is room for. Those that the notes cite matter most."""
    cited = {n for form in notes for name in SECTIONS for p in getattr(form, name) for n in p.sources}
    fitting = []
    for source in sorted(sources, key=lambda s: s.number not in cited):
        if (size := len(_as_text([source])) + 1) <= room:
            fitting.append(source)
            room -= size
    return sorted(fitting, key=lambda s: s.number)


def _groups(sources: list[BriefSource], room: int) -> list[list[BriefSource]]:
    """Fill each group up to the limit, keeping the reports of one event together if they fit."""
    blocks: list[list[BriefSource]] = []
    for source in sources:
        if blocks and source.event is not None and blocks[-1][0].event == source.event:
            blocks[-1].append(source)
        else:
            blocks.append([source])
    groups: list[list[BriefSource]] = [[]]
    for block in blocks:
        for part in [block] if len(_as_text(block)) <= room else [[s] for s in block]:
            if groups[-1] and len(_as_text([*groups[-1], *part])) > room:
                groups.append([])
            groups[-1].extend(part)
    return groups


def _as_text(sources: list[BriefSource]) -> str:
    lines = []
    event = None
    for source in sources:
        if source.event != event:
            if event is not None:
                lines.append("</event>")
            if source.event is not None:
                lines.append(f'<event number="{source.event}">')
            event = source.event
        details = [
            f"Title: {' '.join(source.title.split())}",
            f"Kind: {source.kind}",
            f"Publisher: {source.publisher or 'unknown'}",
            f"Published: {source.published_on or 'unknown'}",
            source.overview,
            *(f"- {f.statement}" for f in source.facts),
            *([f"Grade levels: {', '.join(source.grade_levels)}"] if source.grade_levels else []),
            *([f"Skills: {', '.join(source.skills)}"] if source.skills else []),
        ]
        lines += [f'<entry number="{source.number}">', *(unwrap(d) for d in details), "</entry>"]
    return "\n".join([*lines, "</event>"] if event is not None else lines)


def _forms(forms: list[BriefForm], room: int) -> tuple[str, bool]:
    """The notes as text, and whether any points had to be left out."""
    each = room // len(forms) - 50
    texts, cut = [], False
    for number, form in enumerate(forms, 1):
        form = form.model_copy(deep=True)
        # Drop the last points of the longest section until the notes fit.
        while len(text := form.model_dump_json()) > each:
            longest = max((getattr(form, name) for name in SECTIONS), key=len)
            if len(longest) <= 1:
                break
            longest.pop()
            cut = True
        texts.append(f'<notes number="{number}">\n{unwrap(text)}\n</notes>')
    return "\n".join(texts), cut


# Checking


def check_points(sections: dict[str, list[BriefPoint]], sources: list[BriefSource]) -> None:
    """Tidy the citations and note every problem that can be found without a model."""
    known = {s.number: s for s in sources}
    moved = []
    for name, points in sections.items():
        for point in points:
            _check(name, point, known)
        if name not in ("gaps", "learning_standards"):
            moved += [p for p in points if p.cites and all(known[n].kind == "standard" for n in p.cites)]
            sections[name] = [p for p in points if not any(p is m for m in moved)]
    if moved:
        sections["learning_standards"] = [*sections.get("learning_standards", []), *moved]


def _check(section: str, point: BriefPoint, known: dict[int, BriefSource]) -> None:
    marks = [int(n) for group in MARKS.findall(point.text) for n in group.split(",")]
    text = re.sub(r"(?:\s*,)+(?=\s*[.,;]|\s*$)", "", MARKS.sub("", point.text)) if marks else point.text
    point.text = " ".join(text.split())
    mentions = [int(n) for group in MENTIONS.findall(point.text) for n in re.findall(r"\d+", group)]
    cites = sorted({*point.cites, *marks, *mentions})
    point.cites = [n for n in cites if n in known]
    point.problems = _problems(section, point, [n for n in cites if n not in known], known)


def _problems(section: str, point: BriefPoint, unknown: list[int], known: dict[int, BriefSource]) -> list[str]:
    problems = []
    if unknown:
        problems.append(f"Cites a source that was not selected: {', '.join(map(str, unknown))}")
    if not point.cites:
        # A gap describes what is missing, so there may be nothing to cite.
        return problems if unknown or section == "gaps" else ["No source cited"]
    given = {_digits(n) for c in point.cites for n in NUMBER.findall(_everything(known[c]))}
    missing = [n.rstrip(",") for n in NUMBER.findall(MENTIONS.sub("", point.text)) if _digits(n) not in given]
    if missing:
        problems.append(f"Number not found in the cited sources: {'; '.join(dict.fromkeys(missing))}")
    if late := _late_dates(point.text, [known[c] for c in point.cites]):
        problems.append(f"Date is after the cited sources came out: {'; '.join(late)}")
    return problems


def _late_dates(text: str, sources: list[BriefSource]) -> list[str]:
    """Models tend to add a year to a date that has none, and then often the wrong one."""
    if not all(s.published_on for s in sources):
        return []
    newest, said = max(s.published_on for s in sources), "\n".join(map(_everything, sources))
    late = []
    for found in DATE.finditer(text):
        before, month, after, year = found.groups()
        when = (int(year), MONTHS.index(month) + 1, int(before or after or 1))
        if when > (newest.year, newest.month, newest.day) and found.group() not in said:
            late.append(found.group())
    return late


def _everything(source: BriefSource) -> str:
    facts = [text for f in source.facts for text in (f.statement, f.passage)]
    return "\n".join([source.title, str(source.published_on or ""), source.overview, *facts, *source.grade_levels, *source.skills])


def _digits(number: str) -> str:
    return number.replace(",", "").lstrip("0") or "0"


def changed_sources(brief: Brief, entries: dict[str, Entry]) -> dict[int, Literal["changed", "deleted", "missing"]]:
    """Sources whose entry no longer says what the brief relied on. Filing an entry differently does not count."""
    changed = {}
    for source in brief.sources:
        entry = entries.get(source.entry_id)
        if entry is None:  # perhaps not synced yet
            changed[source.number] = "missing"
        elif entry.deleted:
            changed[source.number] = "deleted"
        elif _relied_on(entry.title, entry.url, entry.summary.overview, entry.summary.key_facts) != _relied_on(
            source.title, source.url, source.overview, source.facts
        ):
            changed[source.number] = "changed"
    return changed


def _relied_on(title, url, overview, facts) -> tuple:
    return title, url, overview, [(f.statement, f.passage) for f in facts]
