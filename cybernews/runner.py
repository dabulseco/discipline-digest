"""Works through the queue. Run with: python -m cybernews.runner"""

import logging
import os
import sqlite3
import subprocess
import sys
import traceback
from collections.abc import Callable
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import lru_cache, partial
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from . import files
from .briefs import write
from .edits import replace_reading
from .extract import Extracted, TooLittleText, Unreadable, extract
from .fetch import FetchError, fetch, original_address
from .incidents import file_entry, possible
from .index import Index
from .jobs import Job, JobQueue
from .llm import LLM, BadModelOutput, ModelMissing, OllamaLLM, OllamaUnavailable
from .models import Brief, BriefRequest, Entry, Extraction, Topic
from .pipeline import MergeFailed, NotEnoughDrafts, SummaryResult, check_passages, date_in_source, summarize
from .profiles import for_collection
from .settings import Settings, app_dir, data_dir, disciplines, load_settings, model_problems
from .store import FolderUnavailable, NewerFormat, NotUsable, RevisionConflict, Store
from .urls import canonical_url


class NothingLeft(Exception):
    """Every entry chosen for a brief has been deleted."""


log = logging.getLogger("cybernews")
ORIGINS = {"link": "pasted link", "text": "pasted text", "pdf": "uploaded PDF"}
EXTRACTED = TypeAdapter(Extracted)
EXPECTED = (FetchError, TooLittleText, Unreadable, NotEnoughDrafts, MergeFailed, FolderUnavailable, NewerFormat, RevisionConflict, NothingLeft)
STATED = ("title", "publisher", "published_on")  # details that a web page may state itself


@dataclass
class Work:
    """One discipline: its collection, its queue, and the models and settings to use."""

    store: Store
    queue: JobQueue
    llm: LLM
    settings: Settings
    latest: Callable[[], tuple[LLM, Settings]] | None = None
    stopped: bool = False  # nothing more can be done for now

    def waits(self) -> bool:
        """A message means that it cannot start now."""
        return any(j.state == "waiting" and not j.message for j in self.queue.all())


def run_pending(
    store: Store,
    queue: JobQueue,
    llm: LLM,
    settings: Settings,
    latest: Callable[[], tuple[LLM, Settings]] | None = None,
) -> int:
    """Process everything that is waiting for one collection. Returns the number of new entries."""
    return run_all(lambda: [Work(store, queue, llm, settings, latest)])


def run_all(find_work: Callable[[], list[Work]]) -> int:
    """Process everything that is waiting, taking a job from each discipline in turn.

    The chosen models can change while there is work, so `latest` is asked for them before each job.
    The collection stays the same, because what is waiting was added to that one.
    """
    with runner_lock() as mine:
        if not mine:
            return 0
        added, more = 0, True
        while more:
            # Looked up again each time, because a discipline may have been added in the meantime.
            work = find_work()
            for w in work:
                w.queue.return_interrupted()
            while active := [w for w in work if not w.stopped]:
                for w in active:
                    added += _next_job(w)
            for w in work:
                fill_vectors(w.store, w.llm, w.settings)
            # Anything added in the meantime could not start a runner of its own.
            more = any(w.waits() for w in find_work())
        return added


def _next_job(work: Work) -> int:
    """Do one job. Returns the number of new entries."""
    if work.latest:
        with suppress(OSError, KeyError):  # being saved at this moment, so the ones from before are used
            work.llm, work.settings = work.latest()
    store, queue, settings = work.store, work.queue, work.settings
    llm = for_collection(work.llm, store.profile)
    try:
        problems = model_problems(settings, llm.list_models())
    except (OllamaUnavailable, BadModelOutput) as e:
        problems = [str(e)]
    if problems:
        queue.explain_waiting(" ".join(problems))
        work.stopped = True
        return 0
    if not (job := queue.claim_next()):
        work.stopped = True
        return 0
    try:
        if job.kind.startswith("reread"):
            _read_again(job, store, queue, llm, settings)
        elif job.kind == "group":
            _group(job, store, queue, llm, settings)
        elif job.kind == "brief":
            _write_brief(job, store, queue, llm, settings)
        else:
            return _add_entry(job, store, queue, llm, settings)
    except (OllamaUnavailable, ModelMissing) as e:
        queue.set_state(job.id, "waiting")
        queue.explain_waiting(str(e))
        work.stopped = True
    except EXPECTED as e:
        log.warning("Job %s needs attention: %s", job.id, type(e).__name__)
        queue.set_state(job.id, "needs_attention", str(e))
    except Exception as e:
        # The error's own message may quote the article, so only its type and location are logged.
        log.error("Job %s failed: %s\n%s", job.id, type(e).__name__, "".join(traceback.format_tb(e.__traceback__)))
        queue.set_state(job.id, "needs_attention", f"Something unexpected went wrong ({type(e).__name__}).")
    return 0


def fill_vectors(store: Store, llm: LLM, settings: Settings) -> Index:
    """Make every entry findable by meaning. A problem here never holds up anything else."""
    index, model = Index(data_dir(settings.key) / "index.sqlite"), settings.embedding_model
    try:
        index.sync(store)
        missing = index.missing_vectors(model) if model else []
        for start in range(0, len(missing), 16):
            group = missing[start : start + 16]
            vectors = llm.embed(model, [text for _, text in group], "document")
            index.save_vectors(model, {id: (text, v) for (id, text), v in zip(group, vectors)})
    except (OllamaUnavailable, BadModelOutput, FolderUnavailable, sqlite3.OperationalError) as e:
        log.warning("Could not prepare search by meaning: %s", type(e).__name__)
    return index


def _add_entry(job: Job, store: Store, queue: JobQueue, llm: LLM, settings: Settings) -> int:
    entries = store.scan().entries
    if any(e.id == job.entry_id for e in entries):  # saved just before an interruption
        _finish(job, queue)
        return 0
    if job.url:
        job = replace(job, url=original_address(job.url))
    canonical = canonical_url(job.url) if job.url else None
    # Pasted text is always kept: it may be the full version of a page that was only partly read.
    if canonical and not job.payload_path and any(e.canonical_url == canonical and not e.deleted for e in entries):
        _finish(job, queue, "This link is already in the collection.")
        return 0

    source = _read(job, queue)
    queue.set_related(job.id, source.related_documents)
    result = _summarize(job, source, store, queue, llm, settings)
    entry = _entry(job, source, result, store, settings)
    store.save_new(entry, source.text)
    try:
        index, others = fill_vectors(store, llm, settings), store.scan().entries
        file_entry(entry, store, llm, settings, _related(entry, others, index, settings), others)
    except (OllamaUnavailable, ModelMissing, FolderUnavailable, RevisionConflict) as e:  # the entry itself is safe
        log.warning("Could not check for reports of the same event: %s", type(e).__name__)
    _finish(job, queue)
    return 1


def _write_brief(job: Job, store: Store, queue: JobQueue, llm: LLM, settings: Settings) -> None:
    if saved := next((b for b in store.briefs() if b.id == job.entry_id), None):  # just before an interruption
        return _finish(job, queue, _save_copies(saved, store))
    request = BriefRequest.model_validate_json(job.payload_path.read_text(encoding="utf-8"))
    incidents = store.resolved_incidents()
    entries = [
        e.model_copy(update={"incident_id": incidents[e.incident_id].id if e.incident_id in incidents else e.incident_id})
        for e in store.scan().entries
        if e.id in request.entry_ids and not e.deleted
    ]
    if not entries:
        raise NothingLeft("Every entry chosen for this brief has been deleted.")
    request.entry_ids = [i for i in request.entry_ids if i in {e.id for e in entries}]
    brief = write(llm, settings, request, entries, lambda state: queue.set_state(job.id, state))
    # Numbered now, because another version may have been written since this one was asked for.
    brief.version = max((b.version for b in store.briefs() if b.series_id == brief.series_id), default=0) + 1
    store.save_brief(brief)
    _finish(job, queue, _save_copies(brief, store))


def _save_copies(brief: Brief, store: Store) -> str | None:
    """The brief is safe already, so a problem here is only mentioned."""
    try:
        store.save_documents(brief)
    except FolderUnavailable as e:
        log.warning("Could not save the Word file and web page of a brief")
        return f"The brief is saved, but its Word file and web page are not. {e}"


def _group(job: Job, store: Store, queue: JobQueue, llm: LLM, settings: Settings) -> None:
    index = fill_vectors(store, llm, settings)
    entries = {e.id: e for e in store.scan().entries}
    news = sorted((e for e in entries.values() if e.kind == "news" and not e.deleted), key=lambda e: e.created_at)
    ids = [e.id for e in news]
    grouped = {e.id for e in news if e.incident_id}
    for number, id in enumerate(ids):
        queue.set_state(job.id, "reading", f"Checking {number + 1} of {len(ids)}")
        # Against earlier entries, and later ones that are never asked about because they have an event already.
        # That way no pair is asked about twice.
        others = [entries[i] for n, i in enumerate(ids) if n < number or i in grouped]
        if file_entry(entries[id], store, llm, settings, _related(entries[id], others, index, settings), others):
            entries |= {e.id: e for e in store.scan().entries}
    _finish(job, queue)


def _related(entry: Entry, others: list[Entry], index: Index, settings: Settings) -> list[str]:
    """The closest in meaning of the entries that could report the same event."""
    if not settings.embedding_model:
        return []
    among = {e.id for e in possible(entry, others)}
    return [r.id for r in index.related_to(entry.id, settings.embedding_model, among)]


def _read_again(job: Job, store: Store, queue: JobQueue, llm: LLM, settings: Settings) -> None:
    """Nothing is saved unless the whole reading works. Running this twice is harmless."""

    def current() -> Entry | None:
        try:
            entry = store.load(job.entry_id)
        except KeyError:
            return None
        return None if entry.deleted else entry

    if (entry := current()) is None:
        return _finish(job, queue, "This entry was deleted, so it was not read again.")
    if job.kind == "reread_page":
        source = _read(job, queue)
        queue.set_related(job.id, source.related_documents)
    else:
        # What a model read may be corrected. Older entries do not say which details those are, unless there was no page.
        from_page = entry.from_page if entry.from_page is not None else STATED if entry.origin == ORIGINS["link"] else ()
        source = Extracted(text=store.source_text(entry.id), **{f: getattr(entry, f) for f in from_page})
    result = _summarize(job, source, store, queue, llm, settings)
    if not result.final.title.strip():
        result.final.title = entry.title
    result.final.publisher = result.final.publisher or entry.publisher
    if not result.final.published_on and entry.published_on and date_in_source(entry.published_on, source.text):
        result.final.published_on = entry.published_on
    new = _entry(job, source, result, store, settings)
    for attempt in range(3):  # someone may be editing the entry
        if (entry := current()) is None:
            return _finish(job, queue, "This entry was deleted, so it was not read again.")
        updated = replace_reading(entry, new)
        check_passages(updated, source.text)
        try:
            store.update(updated, source.text if job.kind == "reread_page" else None)
        except RevisionConflict:
            if attempt == 2:
                raise
        else:
            return _finish(job, queue)


def _summarize(
    job: Job, source: Extracted, store: Store, queue: JobQueue, llm: LLM, settings: Settings
) -> SummaryResult:
    topics = [t for t in store.topics() if t.status != "merged"]
    return summarize(llm, source.text, settings, topics, lambda state: queue.set_state(job.id, state))


def _finish(job: Job, queue: JobQueue, message: str | None = None) -> None:
    queue.set_state(job.id, "done", message)
    queue.discard_contents(job.id)


def _read(job: Job, queue: JobQueue) -> Extracted:
    cache = queue.source_cache(job.id)
    try:
        return EXTRACTED.validate_json(cache.read_bytes())
    except (FileNotFoundError, ValidationError):  # not read yet, or not saved completely
        pass
    if job.payload_path and job.payload_path.suffix == ".txt":
        source = Extracted(text=job.payload_path.read_text(encoding="utf-8"))
    elif job.payload_path:
        source = extract(job.payload_path.read_bytes(), "application/pdf", None)
    else:
        page = fetch(job.url)
        source = extract(page.body, page.content_type, page.url)
    queue.save_source(job.id, EXTRACTED.dump_json(source))
    return source


def _entry(job: Job, source: Extracted, result: SummaryResult, store: Store, settings: Settings) -> Entry:
    now, final = datetime.now(timezone.utc), result.final
    shared = final.model_dump(exclude={"topics", "suggested_topic", "title", "publisher", "published_on"})
    return Entry(
        **shared,
        id=job.entry_id,
        created_at=now,
        updated_at=now,
        retrieved_at=now,
        url=job.url,
        canonical_url=canonical_url(job.url) if job.url else None,
        # What the page itself states beats what a model read.
        title=source.title or final.title.strip() or job.label,
        publisher=source.publisher or final.publisher,
        published_on=source.published_on or final.published_on,
        origin=ORIGINS.get(job.kind, ""),
        topic_ids=[t.id for t in _topics(final, store)],
        drafts=result.drafts,
        primary_model=settings.primary_model,
        from_page=[f for f in STATED if getattr(source, f)],
    )


def _topics(final: Extraction, store: Store) -> list[Topic]:
    # Current topics come last, so that they win over merged ones with the same name.
    known = {t.name.lower(): t for t in sorted(store.topics(), key=lambda t: t.status != "merged")}
    chosen = [store.resolve_topic(known[n].id) for name in final.topics if (n := name.strip().lower()) in known]
    if not chosen and final.suggested_topic:
        chosen = [store.suggest_topic(final.suggested_topic)]
    return list({t.id: t for t in chosen}.values())


# One runner per machine. The operating system releases the lock if the runner crashes.


def runner_lock() -> AbstractContextManager[bool]:
    return files.lock(app_dir() / "runner.lock", wait=0.2)


def is_running() -> bool:
    with runner_lock() as free:
        return not free


def start_in_background() -> None:
    """Start a runner that carries on if the app is closed."""
    logs = app_dir() / "logs"
    logs.mkdir(exist_ok=True)
    detached = (
        {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
        if sys.platform == "win32"
        else {"start_new_session": True}
    )
    with open(logs / "runner-output.log", "ab") as output:
        subprocess.Popen(
            [sys.executable, "-m", "cybernews.runner"],
            cwd=Path(__file__).parent.parent,
            env={**os.environ, "PYTHONUTF8": "1"},
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            **detached,
        )


def main() -> None:
    logs = app_dir() / "logs"
    logs.mkdir(exist_ok=True)
    logging.basicConfig(
        filename=logs / "runner.log", encoding="utf-8", level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    log.info("Added %d entries", run_all(_find_work))


def _find_work() -> list[Work]:
    """Every discipline whose collection can be used now. For the others, what is waiting says why."""
    found = []
    for key in [d.key for d in disciplines()]:
        queue = JobQueue(data_dir(key) / "queue.sqlite")
        try:
            llm, settings = _latest(key)
        except KeyError:  # removed just now
            continue
        if settings.folder is None:
            queue.explain_waiting("Choose a shared folder in Settings.")
            continue
        try:
            store = Store.open(settings.folder)
        except (FolderUnavailable, NotUsable, NewerFormat) as e:
            queue.explain_waiting(str(e), "needs_attention")
            continue
        found.append(Work(store, queue, llm, settings, partial(_latest, key)))
    return found


def _latest(key: str) -> tuple[LLM, Settings]:
    settings = load_settings(key)
    return _ollama(settings.ollama_host), settings


@lru_cache(maxsize=1)
def _ollama(host: str) -> OllamaLLM:
    return OllamaLLM(host)


if __name__ == "__main__":
    main()
