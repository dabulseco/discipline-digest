from datetime import date, timedelta

import pytest

from cybernews.index import Filters, Index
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
