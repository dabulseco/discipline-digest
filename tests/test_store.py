import shutil
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

from cybernews.models import Incident, Topic
from cybernews.store import (
    FolderUnavailable,
    NewerFormat,
    NotUsable,
    RevisionConflict,
    Store,
    TopicNameTaken,
    inspect_folder,
)
from tests.conftest import NOW, make_brief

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


def test_failed_save_puts_the_old_source_back(store, sample_entry, monkeypatch):
    store.save_new(sample_entry, "old text")

    def full(entry):
        raise FolderUnavailable("disk full")

    monkeypatch.setattr(store, "_write_entry", full)
    with pytest.raises(FolderUnavailable):
        store.update(sample_entry, "new text")
    assert store.source_text(sample_entry.id) == "old text"


def test_only_one_of_two_simultaneous_saves_is_accepted(store, sample_entry, monkeypatch):
    store.save_new(sample_entry, "text")
    original, results = store._replace, []

    def slow(*args):
        time.sleep(0.1)  # long enough for the other save to have read the same revision
        original(*args)

    monkeypatch.setattr(store, "_replace", slow)

    def save(title):
        try:
            results.append(store.update(sample_entry.model_copy(update={"title": title})).title)
        except RevisionConflict:
            results.append("refused")

    threads = [threading.Thread(target=save, args=(t,)) for t in ("One", "Two")]
    [t.start() for t in threads], [t.join() for t in threads]
    assert results.count("refused") == 1 and store.load(sample_entry.id).title in results


@pytest.mark.parametrize("failing", ["mkdir", "collection.json"])
def test_failed_setup_is_explained_and_can_be_tried_again(tmp_path, monkeypatch, failing):
    folder = tmp_path / "news"
    folder.mkdir()
    with monkeypatch.context() as m:
        if failing == "mkdir":
            original = Path.mkdir

            def mkdir(self, *args, **options):
                if self.name == "topics":
                    raise OSError(28, "No space left on device")
                original(self, *args, **options)

            m.setattr(Path, "mkdir", mkdir)
        else:
            write = Store._write

            def fail(self, path, text):
                if path.name == failing:
                    raise FolderUnavailable("Could not write")
                write(self, path, text)

            m.setattr(Store, "_write", fail)
        with pytest.raises(FolderUnavailable, match="could not be set up"):
            Store.create(folder, "News")
    assert inspect_folder(folder) == "empty"
    assert Store.create(folder, "News").topics()


def test_part_of_a_collection_is_recognized(store):
    (store.path / "collection.json").unlink()
    assert inspect_folder(store.path) == "incomplete"


@pytest.mark.parametrize("kind", ["topic", "event"])
def test_opposite_merges_leave_one_in_use(store, kind):
    if kind == "topic":
        a, b = store.add_topic("A"), store.add_topic("B")
        save, everything, resolved = store.save_topic, store.topics, store.resolved_topics
    else:
        a, b = (Incident(id=x, name=x, updated_at=NOW) for x in "ab")
        save, everything, resolved = store.save_incident, store.incidents, store.resolved_incidents
    save(a.model_copy(update={"status": "merged", "merged_into": b.id}))
    save(b.model_copy(update={"status": "merged", "merged_into": a.id}))
    winner, loser = sorted((a.id, b.id))
    status = {t.id: t.status for t in everything()}
    assert (status[winner], status[loser]) == ("active", "merged")
    assert resolved()[a.id].id == resolved()[b.id].id == winner


def topic_conflict(store):
    topic = store.add_topic("Botnets")
    mine = topic.model_copy(update={"revision": 2, "name": "Mine"})
    theirs = topic.model_copy(update={"revision": 2, "name": "Theirs", "updated_at": topic.updated_at + timedelta(hours=1)})
    store.save_topic(mine)
    (store.path / "topics" / f"{topic.id} (1).json").write_text(theirs.model_dump_json(), encoding="utf-8")
    return mine, theirs


def test_topic_changed_on_two_computers_is_reported(store):
    mine, theirs = topic_conflict(store)
    assert store.conflicts(Topic) == [(theirs, mine)] and store.conflicts(Incident) == []
    [problem] = store.scan().problems
    assert problem.kind == "conflict_copy" and "Topics page" in problem.detail


@pytest.mark.parametrize("keep", ["Mine", "Theirs"])
def test_topic_conflict_can_be_settled(store, keep):
    mine, theirs = topic_conflict(store)
    store.settle(*((mine, theirs) if keep == "Mine" else (theirs, mine)))
    assert store.conflicts(Topic) == [] and store.resolve_topic(mine.id).name == keep
    assert len(list((store.path / "topics").glob("*.old"))) >= 1


def test_changing_a_topic_keeps_the_version_from_another_computer(store):
    mine, theirs = topic_conflict(store)
    changed = store.change_topic(mine.id, description="New")
    assert (changed.name, store.conflicts(Topic)) == ("Theirs", [(changed, mine)])


def test_identical_copies_of_a_topic_are_not_a_conflict(store):
    topic = store.add_topic("Botnets")
    (store.path / "topics" / f"{topic.id} (1).json").write_text(topic.model_dump_json(), encoding="utf-8")
    assert store.conflicts(Topic) == [] and store.scan().problems == []


def test_save_counts_once_the_entry_is_written(store, sample_entry, monkeypatch):
    """The copy it was based on may be open in another program, which must not undo or deny the save."""
    a, b = conflict(store, sample_entry)

    def busy(path):
        raise FolderUnavailable("in use")

    monkeypatch.setattr(store, "_set_aside", busy)
    saved = store.update(b.model_copy(update={"title": "New"}), "new text")
    assert store.load(a.id) == saved and store.source_text(a.id) == "new text"


def test_same_change_on_two_computers_never_becomes_a_conflict(store):
    topic = store.suggest_topic("Botnets")
    approved = store.change_topic(topic.id, approve=True)
    twin = approved.model_copy(update={"updated_at": approved.updated_at + timedelta(hours=1)})
    (store.path / "topics" / f"{topic.id} (1).json").write_text(twin.model_dump_json(), encoding="utf-8")
    store.change_topic(topic.id, name="Renamed")
    assert store.conflicts(Topic) == [] and store.resolve_topic(topic.id).name == "Renamed"


def at_the_same_time(action):
    results = []

    def run():
        try:
            results.append(action())
        except (RevisionConflict, KeyError) as e:
            results.append(e)

    threads = [threading.Thread(target=run) for _ in range(2)]
    [t.start() for t in threads], [t.join() for t in threads]
    return results


def test_topic_suggested_twice_at_once_is_added_once(store, monkeypatch):
    original = store.save_topic
    monkeypatch.setattr(store, "save_topic", lambda topic: (time.sleep(0.1), original(topic)))
    first, second = at_the_same_time(lambda: store.suggest_topic("Botnets"))
    assert first.id == second.id


def test_settling_twice_at_once_happens_once(store, sample_entry, monkeypatch):
    a, b = conflict(store, sample_entry)
    original = store._replace
    monkeypatch.setattr(store, "_replace", lambda *args: (time.sleep(0.1), original(*args)))
    at_the_same_time(lambda: store.settle(a, b))
    assert store.load(a.id).title == "A's title" and store.load(a.id).revision == 3


def test_changed_copy_of_a_brief_is_never_overwritten(store):
    brief = make_brief()
    [word, page] = store.save_documents(brief)
    word.write_bytes(b"my changes")
    page.unlink()
    assert store.save_documents(brief) == store.documents(brief) == [word, page]
    assert word.read_bytes() == b"my changes" and page.exists()
    assert store.documents(make_brief(id="2026-12-25-ffffffff")) == []
