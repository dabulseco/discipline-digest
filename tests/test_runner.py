import sqlite3
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from cybernews import prompts, runner
from cybernews.edits import apply_edits
from cybernews.extract import Extracted
from cybernews.fetch import Fetched, FetchError
from cybernews.incidents import join
from cybernews.index import Index
from cybernews.jobs import JobQueue
from cybernews.models import KeyFact
from cybernews.store import FolderUnavailable
from tests.conftest import NOW, FakeLLM, make_entry, make_extraction, make_request
from tests.test_extract import fixture, pdf, WORDS

ARTICLE = "The college restored its portal from backups. " * 20


@pytest.fixture
def env(tmp_path, monkeypatch, store, settings):
    monkeypatch.setenv("CYBERNEWS_HOME", str(tmp_path / "app"))
    fetched = []

    def fake_fetch(url):
        fetched.append(url)
        if "blocked" in url:
            raise FetchError("blocked", "This site does not allow automated reading.")
        name = "standards.html" if "standards" in url else "cookie.html" if "cookie" in url else "article.html"
        return Fetched(url, "text/html", fixture(name))

    monkeypatch.setattr(runner, "fetch", fake_fetch)
    e = SimpleNamespace(store=store, settings=settings, llm=FakeLLM(), fetched=fetched)
    e.queue = JobQueue(tmp_path / "app" / "queue.sqlite")
    e.run = lambda: runner.run_pending(e.store, e.queue, e.llm, e.settings)
    e.lock = runner.runner_lock
    e.index = Index(tmp_path / "app" / "index.sqlite")
    e.use_embedding = lambda: setattr(e, "settings", e.settings.model_copy(update={"embedding_model": "e1"}))
    hidden = store.path.with_name("hidden")
    e.hide_folder = lambda: store.path.rename(hidden)
    e.restore_folder = lambda: hidden.rename(store.path)

    def crash_after_save():
        original = e.queue.set_state

        def crash(id, state, message=None):
            if state == "done":
                raise KeyboardInterrupt
            original(id, state, message)

        monkeypatch.setattr(e.queue, "set_state", crash)
        with pytest.raises(KeyboardInterrupt):
            e.run()
        monkeypatch.setattr(e.queue, "set_state", original)

    e.crash_after_save = crash_after_save
    return e


def test_link_becomes_entry(env):
    env.queue.add_link("https://example.com/a?utm_source=x")
    assert env.run() == 1
    [entry] = env.store.scan().entries
    assert entry.canonical_url == "https://example.com/a"
    assert len(entry.drafts) == 3
    assert "No grades were lost" in env.store.source_text(entry.id)
    assert [env.store.resolve_topic(t).name for t in entry.topic_ids] == ["Ransomware"]


def test_details_stated_by_the_page_beat_the_model(env):
    env.llm.final = make_extraction(title="Reworded", publisher="Wrong", published_on=None)
    env.queue.add_link("https://example.com/a")
    env.run()
    [entry] = env.store.scan().entries
    assert entry.title == "Example State portal outage"
    assert (entry.publisher, str(entry.published_on)) == ("Example News", "2026-12-20")


def test_blocked_page_can_be_finished_by_pasting(env):
    job = env.queue.add_link("https://example.com/blocked")
    env.run()
    assert env.queue.get(job.id).state == "needs_attention"
    env.queue.attach_text(job.id, ARTICLE)
    env.run()
    assert env.store.scan().entries[0].url == "https://example.com/blocked"


def test_cookie_notice_needs_attention(env):
    job = env.queue.add_link("https://example.com/cookie")
    env.run()
    assert "paste" in env.queue.get(job.id).message


def test_uploaded_pdf_becomes_entry(env):
    env.queue.add_pdf(pdf(WORDS, WORDS), "report.pdf")
    env.run()
    [entry] = env.store.scan().entries
    assert (entry.origin, entry.url) == ("uploaded PDF", None)


def test_interrupted_job_does_not_duplicate(env):
    job = env.queue.add_link("https://example.com/a")
    env.crash_after_save()
    env.queue.return_interrupted()
    env.run()
    assert [e.id for e in env.store.scan().entries] == [job.entry_id]
    assert env.queue.get(job.id).state == "done"


def test_missing_folder_needs_attention_and_can_retry(env):
    job = env.queue.add_link("https://example.com/a")
    env.hide_folder()
    env.run()
    assert "folder" in env.queue.get(job.id).message.lower()
    assert env.llm.calls == []
    env.restore_folder()
    env.queue.retry(job.id)
    env.run()
    assert len(env.store.scan().entries) == 1


def test_link_already_in_collection_is_not_read_again(env):
    env.store.save_new(make_entry(canonical_url="https://example.com/a"), "text")
    job = env.queue.add_link("https://example.com/a?shem=1")
    assert env.run() == 0
    assert env.fetched == [] and "already" in env.queue.get(job.id).message.lower()


def test_failed_drafts_keep_the_source_for_retry(env):
    job = env.queue.add_link("https://example.com/a")
    env.llm.fail("m1", "m2")
    env.run()
    assert env.queue.get(job.id).state == "needs_attention"
    env.llm.failing.clear()
    env.queue.retry(job.id)
    env.run()
    assert len(env.fetched) == 1 and len(env.store.scan().entries) == 1


def test_stopped_ollama_leaves_jobs_waiting_with_a_reason(env):
    job = env.queue.add_link("https://example.com/a")
    env.llm.running = False
    env.run()
    assert env.queue.get(job.id).state == "waiting" and "Ollama" in env.queue.get(job.id).message


def test_uninstalled_model_leaves_jobs_waiting_with_a_reason(env):
    job = env.queue.add_link("https://example.com/a")
    env.settings = env.settings.model_copy(update={"primary_model": "gone:1b"})
    env.run()
    assert env.queue.get(job.id).state == "waiting" and "gone:1b" in env.queue.get(job.id).message


def test_one_problem_does_not_stop_the_next_job(env):
    env.queue.add_link("https://example.com/blocked")
    env.queue.add_link("https://example.com/a")
    assert env.run() == 1


def test_unexpected_error_is_contained(env, monkeypatch):
    job = env.queue.add_link("https://example.com/a")
    monkeypatch.setattr(runner, "extract", lambda *a: 1 / 0)
    env.run()
    assert env.queue.get(job.id).state == "needs_attention"


def test_new_topic_is_suggested_only_if_none_fits(env):
    env.llm.final = make_extraction(topics=["ransomware"], suggested_topic="Colleges")
    env.queue.add_link("https://example.com/a")
    env.run()
    assert "Colleges" not in {t.name for t in env.store.topics()}
    env.llm.final = make_extraction(topics=["Made up"], suggested_topic="Supply chain")
    env.queue.add_link("https://example.com/b")
    env.run()
    assert {t.status for t in env.store.topics() if t.name == "Supply chain"} == {"suggested"}


def test_linked_standards_are_offered_not_followed(env):
    job = env.queue.add_link("https://example.com/standards")
    env.run()
    assert env.queue.get(job.id).related_documents == ["https://example.com/files/K-12%20Standards_1.0.pdf"]
    assert len(env.fetched) == 1


def test_contents_are_removed_when_done(env):
    job = env.queue.add_text(ARTICLE)
    env.run()
    assert env.queue.get(job.id).state == "done" and not job.payload_path.exists()


def test_second_runner_exits(env):
    env.queue.add_link("https://example.com/a")
    with env.lock() as mine:
        assert mine and env.run() == 0
        assert runner.is_running()
    assert not runner.is_running()


def test_pasted_text_is_never_dropped_as_a_duplicate(env):
    env.store.save_new(make_entry(canonical_url="https://example.com/a"), "short stub")
    env.queue.add_text(ARTICLE, "https://example.com/a")
    assert env.run() == 1
    assert len(env.store.scan().entries) == 2


def test_added_topic_is_offered_to_the_models(env):
    env.store.add_topic("Botnets")
    env.queue.add_link("https://example.com/a")
    env.run()
    assert all("Botnets" in system for _, system, _ in env.llm.calls)


@pytest.fixture
def saved(env):
    entry = make_entry(title="Page title", organizations=["Old"])
    env.store.save_new(entry, "The old text. " * 60)
    env.llm.final = make_extraction(title="Model title", organizations=["New"])
    return entry


def files(store, entry):
    return [(store.path / sub / f"{entry.id}{end}").read_bytes() for sub, end in (("items", ".json"), ("sources", ".md"))]


@pytest.mark.parametrize("download", [True, False])
def test_reading_again_updates_the_entry(env, saved, download):
    job = env.queue.add_reread(saved, download)
    env.run()
    assert env.queue.get(job.id).state == "done"
    [entry] = env.store.scan().entries
    assert (entry.id, entry.revision, entry.organizations) == (saved.id, 2, ["New"])
    assert (entry.origin, entry.url) == (saved.origin, saved.url)
    assert ("No grades were lost" in env.store.source_text(saved.id)) == download
    if not download:
        assert env.fetched == [] and entry.title == "Page title"  # a stated title beats a model's


@pytest.mark.parametrize("problem", ["blocked", "drafts"])
def test_failed_reading_again_leaves_the_entry_alone(env, saved, problem):
    if problem == "blocked":
        saved = env.store.update(saved.model_copy(update={"url": "https://example.com/blocked"}))
    else:
        env.llm.fail("m1", "m2")
    before = files(env.store, saved)
    job = env.queue.add_reread(saved, download=True)
    env.run()
    assert env.queue.get(job.id).state == "needs_attention" and files(env.store, saved) == before


def during_merge(env, action):
    original = env.llm.chat_json

    def chat_json(model, system, user, schema, num_ctx):
        if system.startswith(prompts.MERGE):
            action()
        return original(model, system, user, schema, num_ctx)

    env.llm.chat_json = chat_json


def test_edit_made_while_reading_again_survives(env, saved):
    during_merge(env, lambda: env.store.update(apply_edits(saved, {"organizations": ["Mine"]})))
    env.queue.add_reread(saved, download=False)
    env.run()
    entry = env.store.load(saved.id)
    assert (entry.organizations, entry.revision, len(entry.drafts)) == (["Mine"], 3, 3)


def test_edit_saved_at_the_last_moment_survives(env, saved, monkeypatch):
    original, calls = env.store.update, []

    def update(entry, source_text=None):
        if not calls:
            calls.append(1)
            original(apply_edits(env.store.load(saved.id), {"organizations": ["Mine"]}))
        return original(entry, source_text)

    monkeypatch.setattr(env.store, "update", update)
    env.queue.add_reread(saved, download=False)
    env.run()
    assert env.store.load(saved.id).organizations == ["Mine"] and env.store.load(saved.id).revision == 3


def test_entry_deleted_while_reading_again_stays_deleted(env, saved):
    during_merge(env, lambda: env.store.set_deleted(saved.id, True))
    job = env.queue.add_reread(saved, download=True)
    env.run()
    assert env.store.load(saved.id).deleted and env.store.load(saved.id).revision == 2
    assert env.store.source_text(saved.id).startswith("The old text.")
    assert "deleted" in env.queue.get(job.id).message and env.queue.get(job.id).state == "done"


def test_interrupted_reading_again_leaves_one_entry(env, saved):
    env.queue.add_reread(saved, download=False)
    env.crash_after_save()
    env.run()
    assert len(env.store.scan().entries) == 1 and env.queue.all()[0].state == "done"


def test_edited_facts_are_checked_against_the_new_text(env, saved):
    fact = KeyFact(statement="Edited", passage="The old text.", passage_found=True)
    saved = env.store.update(apply_edits(saved, {"summary.key_facts": [fact]}))
    env.queue.add_reread(saved, download=True)
    env.run()
    [fact] = env.store.load(saved.id).summary.key_facts
    assert fact.statement == "Edited" and not fact.passage_found


def test_new_entries_become_searchable_by_meaning(env):
    env.use_embedding()
    env.store.save_new(make_entry(), "from another computer")
    env.run()  # nothing is waiting
    assert env.index.missing_vectors("e1") == []
    env.queue.add_link("https://example.com/new")
    assert env.run() == 1
    env.index.sync(env.store)
    assert env.index.missing_vectors("e1") == [] and len(env.index.related([0.1, 1, 0, 0], "e1")) == 2


def test_embedding_problem_does_not_affect_jobs(env):
    env.use_embedding()
    env.llm.embed_fails = True
    job = env.queue.add_link("https://example.com/a")
    assert env.run() == 1 and env.queue.get(job.id).state == "done"


def test_nothing_is_embedded_unless_a_model_is_chosen(env):
    env.queue.add_link("https://example.com/a")
    env.run()
    assert env.llm.embedded == []


def test_link_added_while_preparing_search_is_not_left_waiting(env, monkeypatch):
    env.use_embedding()
    env.store.save_new(make_entry(), "text")
    original = env.llm.embed

    def embed(*args):
        if not env.queue.all():
            env.queue.add_link("https://example.com/new")
        return original(*args)

    monkeypatch.setattr(env.llm, "embed", embed)
    assert env.run() == 1 and env.queue.all()[0].state == "done"


def test_new_report_is_grouped_with_an_earlier_one(env):
    env.use_embedding()
    old = make_entry(title="Old", organizations=["Somebody else"])
    env.store.save_new(old, "text")
    env.llm.same_event = {"Old": "yes"}
    env.queue.add_link("https://example.com/new")
    assert env.run() == 1
    assert len({e.incident_id for e in env.store.scan().entries}) == 1 and env.store.load(old.id).incident_id


def test_failed_event_check_still_saves_the_entry(env):
    env.store.save_new(make_entry(), "text")
    env.llm.event_check_fails = True
    job = env.queue.add_link("https://example.com/new")
    assert env.run() == 1 and env.queue.get(job.id).state == "done"
    assert not any(e.incident_id for e in env.store.scan().entries)


def test_older_entries_can_be_checked(env):
    for x in "abc":
        env.store.save_new(make_entry(f"2026-12-25-{x * 8}", canonical_url=x, title=x), "text")
    env.store.save_new(make_entry("2026-12-25-dddddddd", canonical_url="d", title="d", kind="standard"), "text")
    env.llm.same_event = {"a": "yes"}
    job = env.queue.add_group()
    assert env.queue.add_group().id == job.id
    env.run()
    grouped = {e.title for e in env.store.scan().entries if e.incident_id}
    assert env.queue.get(job.id).state == "done" and grouped == {"a", "b", "c"}
    assert len(env.llm.calls) == 2  # each pair is only asked about once


@pytest.fixture
def two(env):
    entries = [make_entry(f"2026-12-25-{x * 8}", canonical_url=x, title=x) for x in "ab"]
    for e in entries:
        env.store.save_new(e, "text")
    return entries


def test_brief_is_written(env, two):
    join(env.store, two[0].id, two[1].id)
    request = make_request([e.id for e in two])
    job = env.queue.add_brief(request)
    assert env.run() == 0
    [brief] = env.store.briefs()
    assert brief.id == request.id and env.queue.get(job.id).state == "done"
    assert [s.event for s in brief.sources] == [1, 1]


def test_interrupted_brief_is_written_once(env, two):
    env.queue.add_brief(make_request([two[0].id]))
    env.crash_after_save()
    calls = len(env.llm.calls)
    env.run()
    assert len(env.store.briefs()) == 1 and len(env.llm.calls) == calls


def test_failed_brief_can_be_retried(env, two):
    env.llm.merge_fails = True
    job = env.queue.add_brief(make_request([two[0].id]))
    env.run()
    assert env.queue.get(job.id).state == "needs_attention" and env.store.briefs() == []
    env.llm.merge_fails = False
    env.queue.retry(job.id)
    env.run()
    assert len(env.store.briefs()) == 1


def test_brief_leaves_out_entries_deleted_meanwhile(env, two):
    job = env.queue.add_brief(make_request([e.id for e in two]))
    env.store.set_deleted(two[0].id, True)
    env.run()
    [brief] = env.store.briefs()
    assert [s.entry_id for s in brief.sources] == brief.entry_ids == [two[1].id]
    job = env.queue.add_brief(make_request([two[0].id]))
    env.run()
    assert "deleted" in env.queue.get(job.id).message and env.queue.get(job.id).state == "needs_attention"


def test_busy_index_does_not_affect_jobs(env, monkeypatch):
    def locked(*args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Index, "sync", locked)
    job = env.queue.add_link("https://example.com/a")
    assert env.run() == 1 and env.queue.get(job.id).state == "done"


def test_versions_are_numbered_when_saved(env, two):
    first = make_request([two[0].id])
    again = [make_request([two[0].id], series_id=first.series_id, version=2) for _ in range(2)]
    for request in (first, *again):
        env.queue.add_brief(request)
    env.run()
    assert sorted(b.version for b in env.store.briefs()) == [1, 2, 3]


def test_damaged_copy_of_a_source_is_downloaded_again(env):
    job = env.queue.add_link("https://example.com/a")
    env.queue.source_cache(job.id).write_text('{"text": "half')
    assert env.run() == 1 and len(env.fetched) == 1


def test_model_removed_while_reading_leaves_the_job_waiting(env, monkeypatch):
    original = runner.fetch

    def fetch_and_remove(url):
        env.llm.models = [m for m in env.llm.models if m.name != "m2"]
        return original(url)

    monkeypatch.setattr(runner, "fetch", fetch_and_remove)
    jobs = [env.queue.add_link(f"https://example.com/{x}") for x in "ab"]
    assert env.run() == 0
    for job in jobs:
        job = env.queue.get(job.id)
        assert job.state == "waiting" and "m2 is not installed" in job.message


def test_model_removed_after_saving_does_not_lose_the_entry(env):
    env.store.save_new(make_entry(), "text")
    during_merge(env, lambda: setattr(env.llm, "models", [m for m in env.llm.models if m.name != "m1"]))
    env.queue.add_link("https://example.com/b")
    assert env.run() == 1 and env.queue.all()[0].state == "done"


def test_changed_models_apply_to_the_next_job(env):
    now = [(env.llm, env.settings)]
    during_merge(env, lambda: now.__setitem__(0, (env.llm, env.settings.model_copy(update={"draft_models": ["m2"]}))))
    for x in "ab":
        env.queue.add_link(f"https://example.com/{x}")
    assert runner.run_pending(env.store, env.queue, env.llm, env.settings, lambda: now[0]) == 2
    assert sorted(len(e.drafts) for e in env.store.scan().entries) == [1, 3]


def test_unreadable_settings_do_not_stop_the_queue(env):
    env.queue.add_link("https://example.com/a")

    def busy():
        raise PermissionError("in use")

    assert runner.run_pending(env.store, env.queue, env.llm, env.settings, busy) == 1


def test_reading_saved_text_again_corrects_what_a_model_got_wrong(env):
    entry = make_entry(title="Wrong", publisher="Wrong", published_on=date(2020, 1, 1), origin="pasted text", url=None)
    env.store.save_new(entry, "Published December 20, 2026. " + "Some text. " * 60)
    env.queue.add_reread(entry, download=False)
    env.run()
    now = env.store.load(entry.id)
    assert (now.title, now.publisher, now.published_on) == ("Example State portal outage", "Example News", date(2026, 12, 20))


def test_reading_saved_text_again_keeps_what_it_cannot_find(env):
    day = date(2026, 12, 20)
    entry = make_entry(title="Kept", publisher="Kept", published_on=day, origin="uploaded PDF", url=None)
    env.store.save_new(entry, "Published December 20, 2026. " + "Some text. " * 60)
    env.llm.final = make_extraction(title=" ", publisher=None, published_on=None)
    env.queue.add_reread(entry, download=False)
    env.run()
    now = env.store.load(entry.id)
    assert (now.title, now.publisher, now.published_on) == ("Kept", "Kept", day)


def test_only_details_from_the_page_are_protected(env, monkeypatch):
    page = Extracted(text=ARTICLE, title="Page title")
    monkeypatch.setattr(runner, "extract", lambda *args: page)
    env.queue.add_link("https://example.com/a")
    env.run()
    [entry] = env.store.scan().entries
    assert (entry.title, entry.publisher, entry.from_page) == ("Page title", "Example News", ["title"])
    env.llm.final = make_extraction(title="Model title", publisher="Corrected")
    env.queue.add_reread(entry, download=False)
    env.run()
    entry = env.store.load(entry.id)
    assert (entry.title, entry.publisher, entry.from_page) == ("Page title", "Corrected", ["title"])


def test_older_entries_are_checked_against_events_that_came_later(env):
    entries = [make_entry(f"2026-12-25-{x * 8}", canonical_url=x, title=x) for x in "abc"]
    for e in entries:
        env.store.save_new(e, "text")
    join(env.store, entries[1].id, entries[2].id)
    env.llm.same_event = {"b": "yes"}
    env.queue.add_group()
    env.run()
    assert len({e.incident_id for e in env.store.scan().entries}) == 1 and env.store.load(entries[0].id).incident_id


def test_later_entries_do_not_crowd_out_earlier_ones(env):
    """All are equally close in meaning, but only earlier ones may be asked about."""
    env.use_embedding()
    for n, x in enumerate("abcdefgh"):
        created = NOW + timedelta(minutes=n)
        entry = make_entry(f"2026-12-25-{x * 8}", canonical_url=x, title=x, organizations=[x], created_at=created)
        env.store.save_new(entry, "text")
    env.queue.add_group()
    env.run()
    asked = [user for _, system, user in env.llm.calls if system.startswith(prompts.SAME_EVENT)]
    assert [user.count("<report ") for user in asked] == [1, 2, 3, 4, 5, 5, 5]


def documents(env):
    return sorted(p.name for p in (env.store.path / "briefs").iterdir())


def test_brief_is_saved_with_word_and_web_copies(env, two):
    request = make_request([two[0].id], title="Attacks: schools", own_title=True)
    env.queue.add_brief(request)
    env.run()
    names = [f"{request.id} Attacks schools v1.docx", f"{request.id} Attacks schools v1.html", f"{request.id}.json"]
    assert documents(env) == names


def test_copies_are_made_after_an_interruption(env, two, monkeypatch):
    env.queue.add_brief(make_request([two[0].id]))
    with monkeypatch.context() as m:
        m.setattr(env.store, "save_documents", lambda brief: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            env.run()
    assert len(documents(env)) == 1
    env.run()
    assert len(documents(env)) == 3 and len(env.store.briefs()) == 1


def test_brief_counts_as_done_if_only_its_copies_fail(env, two, monkeypatch):
    def full(brief):
        raise FolderUnavailable("No space left.")

    monkeypatch.setattr(env.store, "save_documents", full)
    job = env.queue.add_brief(make_request([two[0].id]))
    env.run()
    assert env.queue.get(job.id).state == "done" and "No space left" in env.queue.get(job.id).message


def test_apple_news_link_is_kept_under_the_original_address(env, monkeypatch):
    story = "https://example.com/story"
    monkeypatch.setattr(runner, "original_address", lambda url: story if "apple.news" in url else url)
    env.queue.add_link("https://apple.news/Abc")
    env.run()
    [entry] = env.store.scan().entries
    assert (entry.url, entry.canonical_url) == (story, story)
    again = env.queue.add_link("https://apple.news/Abc")
    env.run()
    assert "already" in env.queue.get(again.id).message and len(env.store.scan().entries) == 1


def test_text_copied_from_apple_news_is_kept_under_the_original_address(env, monkeypatch):
    monkeypatch.setattr(runner, "original_address", lambda url: "https://example.com/blocked")
    job = env.queue.add_link("https://apple.news/Abc")
    env.run()
    assert env.queue.get(job.id).state == "needs_attention" and env.queue.get(job.id).url == "https://apple.news/Abc"
    env.queue.attach_text(job.id, WORDS)
    assert env.run() == 1 and env.store.scan().entries[0].url == "https://example.com/blocked"
