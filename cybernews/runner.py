"""Works through the queue. Run with: python -m cybernews.runner"""

import logging
import os
import sqlite3
import subprocess
import sys
import time
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter

from .briefs import write
from .edits import replace_reading
from .extract import Extracted, TooLittleText, Unreadable, extract
from .fetch import FetchError, fetch
from .incidents import file_entry
from .index import Filters, Index
from .jobs import Job, JobQueue
from .llm import LLM, BadModelOutput, OllamaLLM, OllamaUnavailable
from .models import BriefRequest, Entry, Extraction, Topic
from .pipeline import MergeFailed, NotEnoughDrafts, SummaryResult, check_passages, summarize
from .settings import Settings, app_dir, load_settings, model_problems
from .store import FolderUnavailable, NewerFormat, NotUsable, RevisionConflict, Store
from .urls import canonical_url



class NothingLeft(Exception):
    """Every entry chosen for a brief has been deleted."""


log = logging.getLogger("cybernews")
ORIGINS = {"link": "pasted link", "text": "pasted text", "pdf": "uploaded PDF"}
EXTRACTED = TypeAdapter(Extracted)
EXPECTED = (FetchError, TooLittleText, Unreadable, NotEnoughDrafts, MergeFailed, FolderUnavailable, NewerFormat, RevisionConflict, NothingLeft)


def run_pending(store: Store, queue: JobQueue, llm: LLM, settings: Settings) -> int:
    """Process everything that is waiting. Returns the number of new entries."""
    with runner_lock() as mine:
        if not mine:
            return 0
        added, more = 0, True
        while more:
            added += _run_jobs(store, queue, llm, settings)
            fill_vectors(store, llm, settings)
            # Anything added in the meantime could not start a runner of its own. A message means it cannot start now.
            more = any(j.state == "waiting" and not j.message for j in queue.all())
        return added


def _run_jobs(store: Store, queue: JobQueue, llm: LLM, settings: Settings) -> int:
    queue.return_interrupted()
    try:
        problems = model_problems(settings, llm.list_models())
    except (OllamaUnavailable, BadModelOutput) as e:
        problems = [str(e)]
    if problems:
        queue.explain_waiting(" ".join(problems))
        return 0
    added = 0
    while job := queue.claim_next():
        try:
            if job.kind.startswith("reread"):
                _read_again(job, store, queue, llm, settings)
            elif job.kind == "group":
                _group(job, store, queue, llm, settings)
            elif job.kind == "brief":
                _write_brief(job, store, queue, llm, settings)
            else:
                added += _add_entry(job, store, queue, llm, settings)
        except OllamaUnavailable as e:
            queue.set_state(job.id, "waiting")
            queue.explain_waiting(str(e))
            break
        except EXPECTED as e:
            log.warning("Job %s needs attention: %s", job.id, type(e).__name__)
            queue.set_state(job.id, "needs_attention", str(e))
        except Exception as e:
            # The error's own message may quote the article, so only its type and location are logged.
            log.error("Job %s failed: %s\n%s", job.id, type(e).__name__, "".join(traceback.format_tb(e.__traceback__)))
            queue.set_state(job.id, "needs_attention", f"Something unexpected went wrong ({type(e).__name__}).")
    return added


def fill_vectors(store: Store, llm: LLM, settings: Settings) -> Index:
    """Make every entry findable by meaning. A problem here never holds up anything else."""
    index, model = Index(app_dir() / "index.sqlite"), settings.embedding_model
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
        file_entry(entry, store, llm, settings, _related(entry, fill_vectors(store, llm, settings), settings))
    except (OllamaUnavailable, FolderUnavailable, RevisionConflict) as e:  # the entry itself is safe
        log.warning("Could not check for reports of the same event: %s", type(e).__name__)
    _finish(job, queue)
    return 1


def _write_brief(job: Job, store: Store, queue: JobQueue, llm: LLM, settings: Settings) -> None:
    if any(b.id == job.entry_id for b in store.briefs()):  # saved just before an interruption
        return _finish(job, queue)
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
    _finish(job, queue)


def _group(job: Job, store: Store, queue: JobQueue, llm: LLM, settings: Settings) -> None:
    index = fill_vectors(store, llm, settings)
    entries = {e.id: e for e in store.scan().entries}
    news = sorted((e for e in entries.values() if e.kind == "news" and not e.deleted), key=lambda e: e.created_at)
    ids = [e.id for e in news]
    for number, id in enumerate(ids):
        queue.set_state(job.id, "reading", f"Checking {number + 1} of {len(ids)}")
        # Only against earlier entries, so that no pair is asked about twice.
        earlier = [entries[i] for i in ids[:number]]
        if file_entry(entries[id], store, llm, settings, _related(entries[id], index, settings), earlier):
            entries |= {e.id: e for e in store.scan().entries}
    _finish(job, queue)


def _related(entry: Entry, index: Index, settings: Settings) -> list[str]:
    if not settings.embedding_model:
        return []
    return [r.id for r in index.related_to(entry.id, settings.embedding_model, Filters(kinds=["news"]))]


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
        stated = {"title": entry.title, "publisher": entry.publisher, "published_on": entry.published_on}
        source = Extracted(text=store.source_text(entry.id), **stated)
    result = _summarize(job, source, store, queue, llm, settings)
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
    if cache.exists():
        return EXTRACTED.validate_json(cache.read_bytes())
    if job.payload_path and job.payload_path.suffix == ".txt":
        source = Extracted(text=job.payload_path.read_text(encoding="utf-8"))
    elif job.payload_path:
        source = extract(job.payload_path.read_bytes(), "application/pdf", None)
    else:
        page = fetch(job.url)
        source = extract(page.body, page.content_type, page.url)
    cache.write_bytes(EXTRACTED.dump_json(source))  # so that a retry does not download it again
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
    )


def _topics(final: Extraction, store: Store) -> list[Topic]:
    # Current topics come last, so that they win over merged ones with the same name.
    known = {t.name.lower(): t for t in sorted(store.topics(), key=lambda t: t.status != "merged")}
    chosen = [store.resolve_topic(known[n].id) for name in final.topics if (n := name.strip().lower()) in known]
    if not chosen and final.suggested_topic:
        chosen = [store.suggest_topic(final.suggested_topic)]
    return list({t.id: t for t in chosen}.values())


# One runner per machine. The operating system releases the lock if the runner crashes.


@contextmanager
def runner_lock() -> Iterator[bool]:
    with open(app_dir() / "runner.lock", "a+b") as file:
        mine = False
        for attempt in range(5):
            if mine := _try_lock(file):
                break
            time.sleep(0.05)
        try:
            yield mine
        finally:
            if mine:
                _unlock(file)


def is_running() -> bool:
    with runner_lock() as free:
        return not free


if sys.platform == "win32":
    import msvcrt

    def _try_lock(file) -> bool:
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(file) -> None:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(file) -> bool:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(file) -> None:
        fcntl.flock(file, fcntl.LOCK_UN)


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
    settings, queue = load_settings(), JobQueue(app_dir() / "queue.sqlite")
    if settings.folder is None:
        queue.explain_waiting("Choose a shared folder in Settings.")
        return
    try:
        store = Store.open(settings.folder)
    except (FolderUnavailable, NotUsable, NewerFormat) as e:
        queue.explain_waiting(str(e), "needs_attention")
        return
    log.info("Added %d entries", run_pending(store, queue, OllamaLLM(settings.ollama_host), settings))


if __name__ == "__main__":
    main()
