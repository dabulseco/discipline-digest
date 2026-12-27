import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, timedelta

import pytest

from cybernews.incidents import join
from cybernews.index import SCHEMA, Filters, Index
from cybernews.models import KeyFact, Summary
from tests.conftest import NOW, make_entry


@pytest.fixture
def index_path(tmp_path):
    return tmp_path / "index.sqlite"


@pytest.fixture
def index(index_path):
    return Index(index_path)


def ids(rows):
    return [r.id for r in rows]


def test_finds_words_that_appear_only_in_source(index, store, sample_entry):
    store.save_new(sample_entry, "The attackers used a skimmer device.")
    index.sync(store)
    assert ids(index.search("skimmer")) == [sample_entry.id]
    assert ids(index.search("SKIMMERS device")) == [sample_entry.id]
    assert index.search("skimmer zebra") == []


def test_deleted_index_rebuilds(index_path, store, sample_entry):
    store.save_new(sample_entry, "text")
    Index(index_path).sync(store)
    before = Index(index_path).search()
    index_path.unlink()
    rebuilt = Index(index_path)
    rebuilt.sync(store)
    assert before and rebuilt.search() == before


@contextmanager
def another_program_writes(path, *statements):
    """It has begun when this returns, and is done a moment later."""
    other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    for statement in ("BEGIN IMMEDIATE", *statements):
        other.execute(statement)
    done = threading.Timer(0.3, lambda: other.execute("COMMIT"))
    done.start()
    yield
    done.join()
    other.close()


def test_waits_while_another_program_updates_the_index(index, index_path, store, sample_entry):
    store.save_new(sample_entry, "text")
    with another_program_writes(index_path, "INSERT INTO words VALUES ('x', '', '', '')"):
        index.sync(store)
    assert ids(index.search()) == [sample_entry.id]


def test_index_that_another_program_just_made_is_kept(index_path):
    with another_program_writes(index_path, "CREATE TABLE meta (made_by_other)", f"PRAGMA user_version = {SCHEMA}"):
        Index(index_path)
    with sqlite3.connect(index_path) as db:
        assert [c[1] for c in db.execute("PRAGMA table_info(meta)")] == ["made_by_other"]


def test_damaged_index_is_replaced(index_path, store, sample_entry):
    index_path.write_bytes(b"not a database" * 100)
    store.save_new(sample_entry, "text")
    index = Index(index_path)
    index.sync(store)
    assert ids(index.search()) == [sample_entry.id]


@pytest.mark.parametrize("q", ['"', "AND", "lowe's", "a-b*", "(", "col:val", "NEAR(a b)", "caf\u00e9"])
def test_punctuation_never_breaks_search(index, store, sample_entry, q):
    store.save_new(sample_entry, "text")
    index.sync(store)
    index.search(q)


def test_same_link_from_two_machines_is_flagged(index, store):
    first = make_entry("2026-12-25-aaaaaaaa")
    second = make_entry("2026-12-25-bbbbbbbb", created_at=NOW + timedelta(minutes=1))
    store.save_new(second, "text")
    store.save_new(first, "text")
    index.sync(store)
    assert {r.id: r.duplicate_of for r in index.search()} == {first.id: None, second.id: first.id}


def test_changes_are_picked_up(index, store, sample_entry):
    store.save_new(sample_entry, "text")
    index.sync(store)
    updated = store.update(sample_entry.model_copy(update={"title": "Zebra outage"}))
    index.sync(store)
    assert index.search("zebra")[0].title == "Zebra outage"
    store.update(updated.model_copy(update={"deleted": True}))
    index.sync(store)
    assert index.search() == [] and not index.has_url("https://example.com/a")


def test_source_that_syncs_late_becomes_searchable(index, store, sample_entry):
    store.save_new(sample_entry, "skimmer")
    source = store.path / "sources" / f"{sample_entry.id}.md"
    source.unlink()
    index.sync(store)
    assert index.search("skimmer") == [] and len(index.search()) == 1
    source.write_text("skimmer")
    index.sync(store)
    assert len(index.search("skimmer")) == 1


def test_problems_are_reported_every_time(index, store):
    (store.path / "items" / "bad.json").write_text("{")
    assert [p.kind for p in index.sync(store)] == ["unreadable"]
    assert [p.kind for p in index.sync(store)] == ["unreadable"]


def test_renamed_and_merged_topics_show(index, store):
    a, b = store.suggest_topic("A"), store.suggest_topic("B")
    store.save_new(make_entry(topic_ids=[a.id]), "text")
    index.sync(store)
    assert index.search()[0].topics == ["A"]
    store.save_topic(a.model_copy(update={"status": "merged", "merged_into": b.id}))
    index.sync(store)
    assert index.search()[0].topics == ["B"]
    assert len(index.search(filters=Filters(topic_ids=[b.id]))) == 1


def test_filters_and_sorting(index, store):
    old = make_entry("2026-12-24-aaaaaaaa", kind="report", sectors=["retail"], attack_types=["phishing"],
                     published_on=date(2026, 1, 5), canonical_url="https://example.com/1")
    undated = make_entry("2026-12-25-bbbbbbbb", published_on=None, created_at=NOW - timedelta(hours=1),
                         canonical_url="https://example.com/2")
    for e in (old, undated):
        store.save_new(e, "text")
    index.sync(store)
    assert ids(index.search(filters=Filters(kinds=["report"]))) == [old.id]
    assert ids(index.search(filters=Filters(sectors=["education"]))) == [undated.id]
    assert ids(index.search(filters=Filters(attack_types=["phishing"]))) == [old.id]
    assert ids(index.search(filters=Filters(date_from=date(2026, 12, 1)))) == [undated.id]
    assert ids(index.search(filters=Filters(date_to=date(2026, 12, 1)))) == [old.id]
    assert ids(index.search(sort="added")) == [old.id, undated.id]
    assert ids(index.search(sort="published")) == [undated.id, old.id]
    assert index.facets() == {
        "kinds": ["news", "report"],
        "sectors": ["education", "retail"],
        "attack_types": ["phishing", "ransomware"],
        "organizations": ["Example State"],
        "publishers": ["Example News"],
        "audience": ["college"],
        "grade_levels": [],
    }


def test_best_match_first(index, store):
    store.save_new(make_entry("2026-12-25-aaaaaaaa", canonical_url="https://example.com/1"), "skimmer " + "word " * 500)
    store.save_new(make_entry("2026-12-25-bbbbbbbb", title="Skimmer found", canonical_url="https://example.com/2"), "skimmer")
    index.sync(store)
    assert ids(index.search("skimmer", sort="relevance"))[0] == "2026-12-25-bbbbbbbb"


def test_failed_draft_is_marked(index, store, sample_entry):
    draft = sample_entry.drafts[0].model_copy(update={"status": "failed", "output": None})
    store.save_new(sample_entry.model_copy(update={"drafts": [draft]}), "text")
    index.sync(store)
    assert index.search()[0].has_failed_draft


def test_entry_that_was_briefly_unreadable_comes_back(index, store, sample_entry, monkeypatch):
    store.save_new(sample_entry, "text")
    original = type(store.path).read_text

    def offline(path, *a, **k):
        if path.parent.name == "items":
            raise OSError("offline")
        return original(path, *a, **k)

    with monkeypatch.context() as m:
        m.setattr(type(store.path), "read_text", offline)
        assert index.sync(store)[0].kind == "unreadable"
    assert index.sync(store) == []
    assert ids(index.search()) == [sample_entry.id]


def test_deleted_entries_only_show_when_asked(index, store):
    kept = make_entry("2026-12-25-aaaaaaaa", canonical_url="https://example.com/1", sectors=["retail"])
    gone = make_entry("2026-12-25-bbbbbbbb", canonical_url="https://example.com/2")
    for e in (kept, gone):
        store.save_new(e, "text")
    store.set_deleted(gone.id, True)
    index.sync(store)
    assert ids(index.search()) == ids(index.search("text")) == [kept.id]
    deleted = index.search(filters=Filters(status="deleted"))
    assert ids(deleted) == [gone.id] and deleted[0].deleted
    assert index.has_url("https://example.com/1") and not index.has_url("https://example.com/2")
    assert index.facets()["sectors"] == ["retail"]


def test_deleted_entry_is_not_the_original_of_a_duplicate(index, store):
    older = make_entry("2026-12-25-aaaaaaaa")
    newer = make_entry("2026-12-25-bbbbbbbb", created_at=NOW + timedelta(hours=1))
    for e in (older, newer):
        store.save_new(e, "text")
    index.sync(store)
    assert index.search()[0].duplicate_of == older.id
    store.set_deleted(older.id, True)
    index.sync(store)
    assert index.search()[0].duplicate_of is None


@pytest.mark.parametrize(
    "filter,changes",
    [
        ("organizations", {"organizations": ["Wanted"]}),
        ("publishers", {"publisher": "Wanted"}),
        ("audience", {"audience": ["Wanted"]}),
        ("grade_levels", {"grade_levels": ["Wanted"]}),
    ],
)
def test_each_new_filter(index, store, filter, changes):
    wanted = make_entry("2026-12-25-aaaaaaaa", **changes)
    for e in (wanted, make_entry("2026-12-25-bbbbbbbb")):
        store.save_new(e, "text")
    index.sync(store)
    assert ids(index.search(filters=Filters(**{filter: ["Wanted"]}))) == [wanted.id]
    assert "Wanted" in index.facets()[filter]


def test_status_filters(index, store):
    found = Summary(overview="x", key_facts=[KeyFact(statement="s", passage="p", passage_found=True)])
    missing = Summary(overview="x", key_facts=[KeyFact(statement="s", passage="p", passage_found=False)])
    fine = make_entry("2026-12-25-aaaaaaaa", summary=found, incident_id="i1")
    unsupported = make_entry("2026-12-25-bbbbbbbb", summary=missing, canonical_url="https://example.com/2")
    failed = make_entry("2026-12-25-cccccccc", summary=found, canonical_url="https://example.com/3")
    failed.drafts[0].status = "failed"
    copy = make_entry("2026-12-25-dddddddd", summary=found)
    for e in (fine, unsupported, failed, copy):
        store.save_new(e, "text")
    index.sync(store)
    assert len(index.search()) == 4
    assert ids(index.search(filters=Filters(status="passage_missing"))) == [unsupported.id]
    assert ids(index.search(filters=Filters(status="failed_draft"))) == [failed.id]
    assert ids(index.search(filters=Filters(status="duplicate"))) == [copy.id]


def test_index_from_plan_1_is_rebuilt(index_path, store, sample_entry):
    store.save_new(sample_entry, "text")
    Index(index_path).sync(store)
    db = sqlite3.connect(index_path)
    db.execute("PRAGMA user_version = 1")
    db.commit(), db.close()
    index = Index(index_path)
    assert index.search() == []
    index.sync(store)
    assert ids(index.search()) == [sample_entry.id]


def test_topic_counts_leave_out_deleted_entries(index, store):
    for n in "ab":
        store.save_new(make_entry(f"2026-12-25-{n * 8}", topic_ids=["starter-ransomware"]), "text")
    store.set_deleted("2026-12-25-bbbbbbbb", True)
    index.sync(store)
    assert index.topic_counts() == {"starter-ransomware": 1}


def add_vectors(index, model, **by_letter):
    texts = dict(index.missing_vectors(model))
    index.save_vectors(model, {f"2026-12-25-{k * 8}": (texts[f"2026-12-25-{k * 8}"], v) for k, v in by_letter.items()})


@pytest.fixture
def three(index, store):
    for letter, kind in (("a", "news"), ("b", "report"), ("c", "news")):
        store.save_new(make_entry(f"2026-12-25-{letter * 8}", kind=kind, canonical_url=letter), "text")
    index.sync(store)
    return index


def letters(rows):
    return [r.id[-1] for r in rows]


def test_closest_in_meaning_come_first(three, store):
    add_vectors(three, "e1", a=[0.0, 1.0], b=[1.0, 0.1], c=[5.0, 4.0])
    assert letters(three.related([2.0, 0.0], "e1")) == ["b", "c", "a"]
    assert letters(three.related([2.0, 0.0], "e1", limit=1)) == ["b"]
    assert letters(three.related([2.0, 0.0], "e1", Filters(kinds=["news"]))) == ["c", "a"]
    store.set_deleted("2026-12-25-cccccccc", True)
    three.sync(store)
    assert letters(three.related([2.0, 0.0], "e1")) == ["b", "a"]


def test_vectors_of_two_models_are_never_compared(three):
    add_vectors(three, "e1", a=[1.0], b=[1.0], c=[1.0])
    assert three.missing_vectors("e1") == [] and len(three.missing_vectors("e2")) == 3
    assert three.related([1.0, 2.0], "e2") == []


def test_only_a_change_in_wording_needs_a_new_vector(three, store):
    add_vectors(three, "e1", a=[1.0], b=[1.0], c=[1.0])
    entry = store.load("2026-12-25-aaaaaaaa")
    entry = store.update(entry.model_copy(update={"topic_ids": ["starter-ransomware"], "incident_id": "i1"}))
    three.sync(store)
    assert three.missing_vectors("e1") == []
    store.update(entry.model_copy(update={"title": "Changed"}))
    three.sync(store)
    assert [id for id, _ in three.missing_vectors("e1")] == [entry.id]


def test_vector_of_another_size_is_ignored(three):
    add_vectors(three, "e1", a=[1.0, 0.0], b=[1.0], c=[0.0, 1.0])
    assert letters(three.related([1.0, 0.0], "e1")) == ["a", "c"]


def test_joined_events_show_as_one(index, store):
    a, b = (make_entry(f"2026-12-25-{x * 8}", canonical_url=x, title=x) for x in "ab")
    for e in (a, b):
        store.save_new(e, "text")
    index.sync(store)
    join(store, a.id, b.id)
    index.sync(store)
    rows = index.search()
    assert rows[0].incident_id == rows[1].incident_id is not None and rows[0].incident_name == "a"
    old = store.incidents()[0]
    new = old.model_copy(update={"id": "other", "name": "Renamed"})
    store.save_incident(new)
    store.save_incident(old.model_copy(update={"status": "merged", "merged_into": "other", "revision": 2}))
    index.sync(store)
    assert {(r.incident_id, r.incident_name) for r in index.search()} == {("other", "Renamed")}


def test_slow_folder_does_not_lock_the_index(index, index_path, store, sample_entry, monkeypatch):
    store.save_new(sample_entry, "text")
    original = store.source_text

    def source_text(id):
        other = sqlite3.connect(index_path, timeout=0)  # another part of the app, at the same moment
        other.execute("INSERT INTO vectors VALUES ('x', 'm', '', '')")
        other.commit(), other.close()
        return original(id)

    monkeypatch.setattr(store, "source_text", source_text)
    index.sync(store)
    assert ids(index.search("text")) == [sample_entry.id]


def test_closest_entries_can_be_limited_to_some(index, store):
    ids = [f"2026-12-25-{x * 8}" for x in "abcdefgh"]
    for id in ids:
        store.save_new(make_entry(id, canonical_url=id), "text")
    index.sync(store)
    index.save_vectors("e1", {id: ("text", [1.0, n / 10]) for n, id in enumerate(ids)})
    assert [r.id for r in index.related_to(ids[0], "e1", among={ids[6], ids[7]})] == [ids[6], ids[7]]
