import shutil
from datetime import timedelta

import pytest

from cybernews.store import (
    FolderUnavailable,
    NewerFormat,
    NotUsable,
    RevisionConflict,
    Store,
    inspect_folder,
)

STARTERS = {
    "Ransomware",
    "Data breaches",
    "Phishing and scams",
    "Education sector",
    "AI and security",
    "Learning standards",
}


def write_item(store, name, entry):
    path = store.path / "items" / name
    path.write_text(entry.model_dump_json(), encoding="utf-8")
    return path


def test_create_adds_starter_topics(tmp_path):
    assert {t.name for t in Store.create(tmp_path, "News").topics()} == STARTERS


def test_created_folder_can_be_opened(store):
    assert inspect_folder(store.path) == "collection"
    assert Store.open(store.path).name == "News"


def test_folder_with_unrelated_files_is_not_used(tmp_path):
    (tmp_path / "taxes.xlsx").write_text("x")
    assert inspect_folder(tmp_path) == "other_files"
    with pytest.raises(NotUsable):
        Store.create(tmp_path, "News")


@pytest.mark.parametrize("name", [".DS_Store", "desktop.ini", "Icon\r"])
def test_system_files_still_count_as_empty(tmp_path, name):
    (tmp_path / name).write_text("x")
    assert inspect_folder(tmp_path) == "empty"


def test_missing_folder_is_reported(tmp_path):
    assert inspect_folder(tmp_path / "gone") == "missing"


def test_save_and_load(store, sample_entry):
    store.save_new(sample_entry, "Source caf\u00e9")
    assert store.load(sample_entry.id) == sample_entry
    assert store.source_text(sample_entry.id) == "Source caf\u00e9"


def test_update_raises_the_revision(store, sample_entry):
    store.save_new(sample_entry, "text")
    updated = store.update(sample_entry.model_copy(update={"title": "New"}))
    assert (updated.revision, store.load(sample_entry.id).title) == (2, "New")


def test_stale_update_is_refused(store, sample_entry):
    store.save_new(sample_entry, "text")
    store.update(sample_entry)
    with pytest.raises(RevisionConflict) as e:
        store.update(sample_entry)
    assert e.value.current.revision == 2


def test_conflict_copy_uses_higher_revision_and_is_reported(store, sample_entry):
    store.save_new(sample_entry, "text")
    copy = write_item(store, f"{sample_entry.id} (1).json", sample_entry.model_copy(update={"revision": 5}))
    result = store.scan()
    assert [e.revision for e in result.entries] == [5]
    assert result.problems[0].kind == "conflict_copy"
    assert copy.exists()


def test_equal_revisions_use_the_later_edit(store, sample_entry):
    store.save_new(sample_entry, "text")
    later = sample_entry.model_copy(update={"title": "Later", "updated_at": sample_entry.updated_at + timedelta(hours=1)})
    write_item(store, f"{sample_entry.id} (1).json", later)
    assert store.scan().entries[0].title == "Later"


def test_editing_after_a_conflict_wins(store, sample_entry):
    store.save_new(sample_entry, "text")
    write_item(store, f"{sample_entry.id} (1).json", sample_entry.model_copy(update={"revision": 5}))
    store.update(store.load(sample_entry.id).model_copy(update={"title": "Edited"}))
    assert store.scan().entries[0].title == "Edited"


def test_half_synced_file_does_not_hide_others(store, sample_entry):
    store.save_new(sample_entry, "text")
    (store.path / "items" / "bad.json").write_text('{"id": "20')
    result = store.scan()
    assert len(result.entries) == 1 and result.problems[0].kind == "unreadable"


def test_newer_format_is_read_only(store, sample_entry):
    newer = sample_entry.model_copy(update={"format_version": 2})
    write_item(store, f"{newer.id}.json", newer)
    assert store.scan().problems[0].kind == "newer_format"
    with pytest.raises(NewerFormat):
        store.update(newer)


def test_missing_folder_is_never_recreated(store, sample_entry):
    shutil.rmtree(store.path)
    with pytest.raises(FolderUnavailable):
        store.save_new(sample_entry, "text")
    with pytest.raises(FolderUnavailable):
        store.scan()
    assert not store.path.exists()


def test_suggested_topic_is_reused_whatever_the_case(store):
    first = store.suggest_topic("Supply chain")
    assert first.status == "suggested"
    assert store.suggest_topic(" supply CHAIN ").id == first.id
    assert store.suggest_topic("ransomware").status == "active"


def test_merged_topics_resolve_even_in_a_loop(store):
    a, b = store.suggest_topic("A"), store.suggest_topic("B")
    store.save_topic(a.model_copy(update={"status": "merged", "merged_into": b.id}))
    assert store.resolve_topic(a.id).id == b.id
    store.save_topic(b.model_copy(update={"status": "merged", "merged_into": a.id}))
    assert store.resolve_topic(a.id).id in {a.id, b.id}


def test_starter_topics_are_the_same_on_every_machine(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    assert {t.id for t in Store.create(a, "A").topics()} == {t.id for t in Store.create(b, "B").topics()}
