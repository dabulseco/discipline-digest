from types import SimpleNamespace

import pytest

from cybernews import runner
from cybernews.extract import Extracted
from cybernews.fetch import Fetched, FetchError
from cybernews.jobs import JobQueue
from tests.conftest import FakeLLM, make_entry, make_extraction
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
