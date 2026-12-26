"""Three separate drafts, one merged summary, and checks that do not rely on a model."""

import json
import re
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import TypeVar

from . import prompts
from .llm import LLM, BadModelOutput, ModelInfo, PromptTooLong, find_models
from .models import Draft, Entry, Extraction, Topic
from .settings import Settings

T = TypeVar("T")
MAX_CONTEXT = 32768
RESERVED_TOKENS = 8000  # instructions and reply
CHARS_PER_TOKEN = 3
EXCERPT_MARGIN = 200
SMALLEST_PART = 1000
COMFORTABLE_CONTEXT = 16000  # below this, long sources lose detail
PAGE = re.compile(r"\[page (\d+)\]\n?")


class NotEnoughDrafts(Exception):
    def __init__(self, drafts: list[Draft], errors: list[str] | None = None):
        errors = errors or [d.error for d in drafts if d.error]
        super().__init__(f"Too few models finished their drafts. {'; '.join(errors)}")
        self.drafts = drafts


class MergeFailed(Exception):
    def __init__(self, drafts: list[Draft], reason: str):
        super().__init__(f"The primary model could not combine the drafts. {reason}")
        self.drafts = drafts


@dataclass(frozen=True)
class SummaryResult:
    final: Extraction
    drafts: list[Draft]


def summarize(
    llm: LLM, source: str, settings: Settings, topics: list[Topic], on_state: Callable[[str], None]
) -> SummaryResult:
    names = settings.draft_models
    models = find_models(llm, [*names, settings.primary_model])

    on_state("summarizing")
    with ThreadPoolExecutor(max_workers=len(names) if settings.run_together else 1) as pool:
        drafts = list(pool.map(lambda name: _draft(llm, models[name], source, topics), names))
    good = [d for d in drafts if d.status == "ok"]
    if len(good) < min(2, len(names)):
        raise NotEnoughDrafts(drafts)

    on_state("merging")
    try:
        final = _merge(llm, models[settings.primary_model], source, good, topics)
    except BadModelOutput as e:
        raise MergeFailed(drafts, str(e)) from e

    for output in [final, *(d.output for d in good)]:
        check_passages(output, source)
        if output.published_on and not date_in_source(output.published_on, source):
            output.published_on = None
    return SummaryResult(final, drafts)


def _draft(llm: LLM, model: ModelInfo, source: str, topics: list[Topic]) -> Draft:
    details = {"model": model.name, "is_cloud": model.is_cloud}
    try:
        output = _read_all(llm, model, source, topics)
    except BadModelOutput as e:
        return Draft(**details, created_at=_now(), status="failed", error=str(e))
    return Draft(**details, created_at=_now(), status="ok", output=output)


def _read_all(llm: LLM, model: ModelInfo, source: str, topics: list[Topic]) -> Extraction:
    num_ctx, room = limits(model)
    parts = split_text(unwrap(source), room)
    notes = []
    number = 0
    while number < len(parts):
        label = f"Part {number + 1} of {len(parts)}.\n" if len(parts) > 1 else ""
        user = f"{label}<source>\n{parts[number]}\n</source>"
        try:
            notes.append(llm.chat_json(model.name, prompts.draft_system(topics), user, Extraction, num_ctx))
            number += 1
        except PromptTooLong:  # dense text, such as tables of codes, takes more room than usual
            if len(parts[number]) <= SMALLEST_PART:
                raise
            parts[number : number + 1] = split_text(parts[number], len(parts[number]) // 2 + 1)
    system = prompts.combine_system(topics)
    while len(notes) > 1:
        notes = [
            shrinking(room, lambda r: llm.chat_json(model.name, system, _notes(group, r), Extraction, num_ctx))
            if len(group) > 1
            else group[0]
            for group in _groups(notes, room)
        ]
    return notes[0]


def _merge(llm: LLM, model: ModelInfo, source: str, drafts: list[Draft], topics: list[Topic]) -> Extraction:
    num_ctx, room = limits(model)

    def attempt(room: int) -> Extraction:
        # The drafts come first; excerpts from the source fill whatever room is left.
        notes = _notes([d.output for d in drafts], room - 200)
        excerpts = unwrap(_excerpts(source, drafts, room - len(notes) - 100))
        user = f"{notes}\n<source>\n{excerpts}\n</source>"
        return llm.chat_json(model.name, prompts.merge_system(topics), user, Extraction, num_ctx)

    return shrinking(room, attempt)


def shrinking(room: int, attempt: Callable[[int], T]) -> T:
    """Try again with less text for as long as it does not fit."""
    while True:
        try:
            return attempt(room)
        except PromptTooLong:
            if room <= SMALLEST_PART:
                raise
            room //= 2


def limits(model: ModelInfo) -> tuple[int, int]:
    num_ctx = min(model.context_length or 8192, MAX_CONTEXT)
    return num_ctx, max(num_ctx - RESERVED_TOKENS, num_ctx // 2) * CHARS_PER_TOKEN - 200


def _groups(notes: list[Extraction], room: int) -> list[list[Extraction]]:
    """Consecutive notes that fit together, always at least two so that the work ends."""
    groups: list[list[Extraction]] = [[]]
    for note in notes:
        size = sum(len(_as_json(n)) + 50 for n in [*groups[-1], note])
        if len(groups[-1]) >= 2 and size > room:
            groups.append([])
        groups[-1].append(note)
    return groups


def _notes(outputs: list[Extraction], room: int) -> str:
    each = room // len(outputs) - 50
    return "\n".join(
        f'<notes number="{n}">\n{unwrap(_as_json(_shorten(o, each)))}\n</notes>' for n, o in enumerate(outputs, 1)
    )


def _shorten(output: Extraction, room: int) -> Extraction:
    """Leave out whole items, least important last, until the notes fit."""
    output = output.model_copy(deep=True)
    facts, lessons = output.summary.key_facts, output.summary.lessons
    while len(_as_json(output)) > room:
        if len(facts) > 1:
            facts.pop()
        elif len(lessons) > 1:
            lessons.pop()
        elif any(extras := [output.tags, output.skills, output.organizations, output.audience]):
            max(extras, key=len).pop()
        else:
            break
    return output


def _as_json(output: Extraction) -> str:
    data = output.model_dump(mode="json", exclude={"summary": {"key_facts": {"__all__": {"page", "passage_found"}}}})
    return json.dumps(data, ensure_ascii=False)


def _excerpts(source: str, drafts: list[Draft], room: int) -> str:
    """The passages the drafts rely on, with some of the text around them."""
    if len(source) <= room:
        return source
    spans = []
    for draft in drafts:
        for fact in draft.output.summary.key_facts:
            words = [re.escape(w) for w in fact.passage.split()]
            found = re.search(r"\s+".join(words), source, re.IGNORECASE) if words else None
            if found:
                spans.append((max(0, found.start() - EXCERPT_MARGIN), found.end() + EXCERPT_MARGIN))
    merged: list[list[int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    text = "\n[...]\n".join(source[start:end] for start, end in merged) or source
    return text[: max(room, 0)]


def split_text(text: str, max_chars: int) -> list[str]:
    """Split at a paragraph, line or word break if there is one in the second half of a part."""
    parts = []
    while len(text) > max_chars:
        for separator in ("\n\n", "\n", " "):
            cut = text.rfind(separator, max_chars // 2, max_chars)
            if cut > 0:
                break
        else:
            cut = max_chars
        parts.append(text[:cut])
        text = text[cut:]
    return [*parts, text]


def passage_in_source(passage: str, source: str) -> bool:
    wanted = _plain(passage)
    return bool(wanted) and wanted in _plain(source)


def date_in_source(day: date, source: str) -> bool:
    """Whether the source gives this full date, rather than only a month or a year."""
    d, m, y = rf"0?{day.day}", rf"0?{day.month}", str(day.year)
    name = rf"{day:%b}[a-z]*\.?"
    forms = [
        rf"{y}-{m}-{d}",
        rf"{name}\s+{d}(?:st|nd|rd|th)?,?\s+{y}",
        rf"{d}(?:st|nd|rd|th)?\s+(?:of\s+)?{name},?\s+{y}",
        rf"{m}[/.]{d}[/.]{y}",
        rf"{d}[/.]{m}[/.]{y}",
    ]
    return any(re.search(rf"(?<!\d){form}(?!\d)", source, re.IGNORECASE) for form in forms)


def check_passages(output: Extraction | Entry, source: str) -> None:
    whole = _plain(source)
    pieces = PAGE.split(source)
    pages = [(int(n), _plain(text)) for n, text in zip(pieces[1::2], pieces[2::2])]
    for fact in output.summary.key_facts:
        wanted = _plain(fact.passage)
        fact.passage_found = bool(wanted) and wanted in whole
        fact.page = next((n for n, text in pages if wanted in text), None) if fact.passage_found else None


def _plain(text: str) -> str:
    """Ignore differences that come from layout: case, spacing, quote marks, hyphens and page breaks."""
    text = unicodedata.normalize("NFKC", PAGE.sub("", text)).casefold()
    text = re.sub(r"[\s\"'`\u2018-\u201f\u00ad\u2010-\u2015-]+", "", text)
    return text.strip(".,;:\u2026")


def unwrap(text: str) -> str:
    """Stop a source from closing the tags it is wrapped in."""
    return re.sub(r"<(\s*/?\s*(?:source|notes|new|reports?|events?|entry|points?|summary)\b)", r"(\1", text, flags=re.IGNORECASE)


def _now() -> datetime:
    return datetime.now(timezone.utc)
