import pytest

from cybernews.models import BriefRequest
from tests.conftest import make_request

from cybernews.jobs import JobQueue


@pytest.fixture
def queue(tmp_path):
    return JobQueue(tmp_path / "queue.sqlite")


def test_jobs_are_claimed_oldest_first(queue):
    a, b = queue.add_link("https://example.com/a"), queue.add_link("https://example.com/b")
    assert [queue.claim_next().id, queue.claim_next().id, queue.claim_next()] == [a.id, b.id, None]
    assert queue.get(a.id).state == "reading"


def test_same_link_is_queued_once(queue):
    a = queue.add_link("https://example.com/a?utm_source=x")
    assert queue.add_link("https://example.com/a").id == a.id
    assert len(queue.all()) == 1


def test_finished_link_can_be_added_again(queue):
    a = queue.add_link("https://example.com/a")
    queue.set_state(a.id, "done")
    assert queue.add_link("https://example.com/a").id != a.id


def test_interrupted_jobs_go_back_in_line(queue):
    job = queue.add_link("https://example.com/a")
    queue.claim_next()
    queue.set_state(job.id, "merging")
    queue.return_interrupted()
    assert queue.get(job.id).state == "waiting"


def test_problem_jobs_wait_for_the_user(queue):
    job = queue.add_link("https://example.com/a")
    queue.set_state(job.id, "needs_attention", "Blocked.")
    queue.return_interrupted()
    assert (queue.get(job.id).state, queue.get(job.id).message) == ("needs_attention", "Blocked.")
    queue.retry(job.id)
    assert (queue.get(job.id).state, queue.get(job.id).message) == ("waiting", None)


def test_pdf_and_text_contents_are_kept(queue):
    pdf, text = queue.add_pdf(b"%PDF-x", "my report.pdf"), queue.add_text("caf\u00e9", "https://example.com/p")
    assert pdf.payload_path.read_bytes() == b"%PDF-x" and pdf.label == "my report.pdf"
    assert text.payload_path.read_text(encoding="utf-8") == "caf\u00e9" and text.url == "https://example.com/p"


def test_a_job_can_be_removed(queue):
    job = queue.add_text("some text")
    queue.remove(job.id)
    assert queue.all() == [] and not job.payload_path.exists()


def test_entry_is_queued_once_for_reading_again(queue, sample_entry):
    job = queue.add_reread(sample_entry, download=True)
    assert (job.kind, job.entry_id, job.url) == ("reread_page", sample_entry.id, sample_entry.url)
    assert queue.add_reread(sample_entry, download=False).id == job.id
    assert queue.add_link(sample_entry.url).id != job.id
    queue.set_state(job.id, "done")
    assert queue.add_reread(sample_entry, download=False).kind == "reread_text"


def test_a_job_that_has_started_cannot_be_removed(queue):
    job = queue.add_link("https://example.com/a")
    queue.claim_next()
    assert not queue.remove(job.id) and queue.get(job.id)
    queue.return_interrupted()
    assert queue.remove(job.id) and queue.all() == []


def test_brief_goes_ahead_of_waiting_links(queue):
    queue.add_link("https://example.com/a")
    request = make_request(["e1"])
    job = queue.add_brief(request)
    assert (job.kind, job.entry_id, job.label) == ("brief", request.id, request.title)
    assert BriefRequest.model_validate_json(job.payload_path.read_text(encoding="utf-8")) == request
    assert queue.claim_next().id == job.id and queue.claim_next().kind == "link"


def test_another_way_of_reading_replaces_a_failed_one(queue, sample_entry):
    failed = queue.add_reread(sample_entry, download=True)
    queue.set_state(failed.id, "needs_attention", "Blocked.")
    job = queue.add_reread(sample_entry, download=False)
    assert (job.kind, job.state) == ("reread_text", "waiting") and [j.id for j in queue.all()] == [job.id]


def test_failed_event_check_can_be_started_again(queue):
    queue.set_state(queue.add_group().id, "needs_attention", "Failed.")
    assert queue.add_group().state == "waiting" and len(queue.all()) == 1


def test_interrupted_copy_of_a_source_never_looks_complete(queue, monkeypatch):
    job = queue.add_link("https://example.com/a")

    def interrupted(*args):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr("cybernews.files.os.replace", interrupted)
        with pytest.raises(KeyboardInterrupt):
            queue.save_source(job.id, b"{}")
    assert not queue.source_cache(job.id).exists()
    queue.save_source(job.id, b"{}")
    assert queue.source_cache(job.id).read_bytes() == b"{}"
    queue.discard_contents(job.id)
    assert list(queue.source_cache(job.id).parent.iterdir()) == []
