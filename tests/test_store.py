import shutil
from datetime import timedelta

import pytest

from cybernews.store import (
    FolderUnavailable,
    NewerFormat,
    NotUsable,
    RevisionConflict,
    Store,
    TopicNameTaken,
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


def test_delete_can_be_undone(store, sample_entry):
    store.save_new(sample_entry, "text")
    assert store.set_deleted(sample_entry.id, True).deleted
    assert store.source_text(sample_entry.id) == "text"
    assert not store.set_deleted(sample_entry.id, False).deleted
    assert store.load(sample_entry.id).revision == 3


def test_topic_cannot_take_a_name_in_use(store):
    topic = store.add_topic("Botnets")
    with pytest.raises(TopicNameTaken) as e:
        store.change_topic(topic.id, name=" ransomWARE ")
    assert e.value.existing.name == "Ransomware"
    with pytest.raises(TopicNameTaken):
        store.add_topic("botnets")
    assert store.change_topic(topic.id, name="BotNets").name == "BotNets"


def test_blank_topic_name_is_refused(store):
    with pytest.raises(ValueError):
        store.add_topic("  ")


def test_suggested_topic_can_be_approved(store):
    topic = store.suggest_topic("Botnets")
    approved = store.change_topic(topic.id, description="Networks of hijacked devices.", approve=True)
    assert (approved.status, approved.revision, approved.name) == ("active", 2, "Botnets")
    assert store.resolve_topic(topic.id) == approved


def test_topic_cannot_be_merged_into_itself_or_back(store):
    a, b = store.add_topic("A"), store.add_topic("B")
    store.merge_topic(a.id, b.id)
    assert store.resolve_topic(a.id).id == b.id
    for source, target in ((b.id, a.id), (b.id, b.id)):
        with pytest.raises(ValueError):
            store.merge_topic(source, target)


def test_name_of_a_merged_topic_can_be_used_again(store):
    a, b = store.add_topic("A"), store.add_topic("B")
    store.merge_topic(a.id, b.id)
    assert store.suggest_topic("a").id == b.id  # until then, it leads to the topic it became part of
    again = store.add_topic("A")
    assert again.id != a.id and store.suggest_topic("a").id == again.id


def conflict(store, entry):
    """Two people edited revision 1 while offline; the sync program kept both files."""
    store.save_new(entry, "text")
    a = entry.model_copy(update={"revision": 2, "title": "A's title"})
    b = entry.model_copy(update={"revision": 2, "title": "B's title", "updated_at": entry.updated_at + timedelta(hours=1)})
    write_item(store, f"{entry.id}.json", a)
    write_item(store, f"{entry.id} (1).json", b)
    return a, b


def test_saving_after_a_conflict_keeps_the_other_version(store, sample_entry):
    a, b = conflict(store, sample_entry)
    assert store.load(a.id).title == "B's title" and store.other_versions(b) == [a]
    saved = store.update(b.model_copy(update={"user_notes": "note"}))
    assert store.load(a.id) == saved
    assert store.other_versions(saved) == [a]  # B's older file became part of the saved one


def test_settled_version_is_set_aside_not_deleted(store, sample_entry):
    a, b = conflict(store, sample_entry)
    store.settle(b, a)
    assert store.other_versions(b) == [] and store.load(a.id) == b
    assert any("A's title" in p.read_text() for p in (store.path / "items").iterdir())
