"""The app with several disciplines."""

import pytest

from cybernews import notes, runner, ui
from cybernews.jobs import JobQueue
from cybernews.models import BriefPoint, Profile
from cybernews.profiles import SuggestedTopics
from cybernews.settings import FIRST, add_discipline, data_dir, disciplines, load_settings, save_settings
from cybernews.store import Store
from tests.conftest import make_brief, make_entry
from tests.test_app import ADD, BRIEFS, app_env, button, field, open_page, ready, words  # noqa: F401

SETTINGS, APP = "app_pages/settings.py", "streamlit_app.py"
BIOLOGY = Profile(subject="biology", category_label="Research area")


@pytest.fixture
def bio(ready, tmp_path):  # noqa: F811
    folder = tmp_path / "bio"
    folder.mkdir()
    store = Store.create(folder, "Biology", BIOLOGY, {"Genetics": ""})
    ready.save_new(make_entry(title="A breach"), "text")
    store.save_new(make_entry("2026-12-25-bbbbbbbb", title="A new frog", attack_types=["taxonomy"]), "text")
    store.key = add_discipline("Biology", folder, notes=["BioNews"])
    return store


def picker(at):
    return field(at.selectbox, "Discipline")


def queue_of(key):
    return JobQueue(data_dir(key) / "queue.sqlite")


def test_there_is_no_picker_with_one_discipline(ready):  # noqa: F811
    assert not [s for s in open_page(APP).selectbox if s.label == "Discipline"]


def test_switching_shows_the_other_collection_and_is_remembered(bio):
    at = open_page(APP)
    assert list(at.dataframe[0].value["Title"]) == ["A breach"]
    field(at.text_input, "Search").input("breach").run()
    picker(at).select(bio.key).run()
    assert not at.exception and list(at.dataframe[0].value["Title"]) == ["A new frog"]
    assert field(at.text_input, "Search").value == ""
    assert [m.label for m in at.multiselect if m.label in ("Research area", "Attack type")] == ["Research area"]
    assert list(open_page(APP).dataframe[0].value["Title"]) == ["A new frog"]


def test_two_tabs_keep_to_their_own_discipline(bio):
    one, two = open_page(ADD), open_page(ADD, **{"in": bio.key})
    field(one.text_area, "Links").input("https://example.com/main").run()
    field(two.text_area, "Links").input("https://example.com/bio").run()
    button(two, "Add 1 link").click().run()
    button(one, "Add 1 link").click().run()
    assert [j.url for j in queue_of(FIRST).all()] == ["https://example.com/main"]
    assert [j.url for j in queue_of(bio.key).all()] == ["https://example.com/bio"]


def test_citation_opens_the_entry_in_its_own_discipline(bio):
    brief = make_brief(sections={"what_happened": [BriefPoint(text="A frog.", cites=[1])]})
    brief.sources[0].entry_id = "2026-12-25-bbbbbbbb"
    bio.save_brief(brief)
    assert f"(/?entry=2026-12-25-bbbbbbbb&in={bio.key})" in words(open_page(BRIEFS, brief=brief.id, **{"in": bio.key}))
    at = open_page(APP, entry="2026-12-25-bbbbbbbb", **{"in": bio.key})
    assert "A new frog" in words(at) and "Research area" in words(at) and picker(at).value == bio.key


def test_discipline_that_is_not_on_this_computer_is_explained(bio):
    at = open_page(APP, **{"in": "2020-01-01-aaaaaaaa"})
    assert "not on this computer" in words(at) and picker(at).value == FIRST


def test_notes_belong_to_the_discipline(bio, monkeypatch):
    monkeypatch.setattr(notes, "available", lambda: True)
    asked = []
    monkeypatch.setattr(notes, "read_links", lambda names: (asked.append(names) or [], []))
    button(open_page(ADD, **{"in": bio.key}), "Check Notes").click().run()
    assert asked == [["BioNews"]]


def test_work_on_another_discipline_is_named(bio):
    queue_of(bio.key).set_state(queue_of(bio.key).add_link("https://example.com/a").id, "summarizing")
    with runner.runner_lock():
        [status] = open_page(APP).status
    assert status.label.startswith("Biology: Writing drafts")


# Setting up


def fill(at, folder):
    field(at.text_input, "Folder for the new discipline").input(str(folder)).run()
    field(at.text_input, "Name of the new discipline").input("Marine biology")
    field(at.text_input, "Subject").input("life in the sea")
    field(at.text_input, "Category label").input("Habitat")
    field(at.text_area, "Starter topics").input("Coral reefs: Reefs and what lives there.\nWhales\nwhales")
    at.run()


def test_discipline_can_be_added(ready, tmp_path):  # noqa: F811
    at = open_page(SETTINGS)
    fill(at, tmp_path / "sea")  # made by the app, because the folder it goes in is there
    button(at, "Add discipline").click().run()
    assert not at.exception and [d.name for d in disciplines()] == ["Cybersecurity", "Marine biology"]
    store = Store.open(tmp_path / "sea")
    assert store.profile == Profile(subject="life in the sea", category_label="Habitat")
    assert {(t.name, t.description) for t in store.topics()} == {("Coral reefs", "Reefs and what lives there."), ("Whales", "")}
    assert load_settings().name == "Marine biology" and load_settings(FIRST).folder == ready.path
    at = open_page(APP)
    assert picker(at).value == load_settings().key and "library is empty" in words(at)


def test_topics_can_be_suggested_and_changed(ready, app_env, monkeypatch):  # noqa: F811
    reply = SuggestedTopics.model_validate({"topics": [{"name": "Reefs", "description": "Coral."}, {"name": "Whales"}]})
    monkeypatch.setattr(app_env, "chat_json", lambda *args: reply)
    at = open_page(SETTINGS)
    field(at.text_input, "Folder for the new discipline").input(str(ready.path.parent / "sea")).run()
    assert button(at, "Suggest topics").disabled
    field(at.text_input, "Subject").input("life in the sea").run()
    button(at, "Suggest topics").click().run()
    assert not at.exception and field(at.text_area, "Starter topics").value == "Reefs: Coral.\nWhales"


def test_shared_discipline_is_joined_without_typing_it_again(ready, tmp_path):  # noqa: F811
    folder = tmp_path / "shared-bio"
    folder.mkdir()
    Store.create(folder, "Biology", BIOLOGY, {"Genetics": ""})
    at = open_page(SETTINGS)
    field(at.text_input, "Folder for the new discipline").input(str(folder)).run()
    assert "Biology" in words(at) and not [t for t in at.text_input if t.label.startswith("Subject")]
    button(at, "Add discipline").click().run()
    assert not at.exception and [d.name for d in disciplines()] == ["Cybersecurity", "Biology"]


@pytest.mark.parametrize("where", ["", "inside", ".."])
def test_folders_of_disciplines_may_not_overlap(ready, where):  # noqa: F811
    folder = ready.path / where if where else ready.path
    if where == "inside":
        folder.mkdir()
    at = open_page(SETTINGS)
    field(at.text_input, "Folder for the new discipline").input(str(folder)).run()
    assert "Cybersecurity" in "".join(e.value for e in at.error) and len(disciplines()) == 1


def test_incomplete_form_adds_nothing(ready, tmp_path):  # noqa: F811
    at = open_page(SETTINGS)
    field(at.text_input, "Folder for the new discipline").input(str(tmp_path / "sea")).run()
    assert button(at, "Add discipline").disabled and not (tmp_path / "sea").exists()


def test_discipline_can_be_removed_from_this_computer(bio):
    at = open_page(SETTINGS, **{"in": bio.key})
    button(at, "Remove from this computer").click().run()
    assert not at.exception and [d.name for d in disciplines()] == ["Cybersecurity"]
    assert len(Store.open(bio.path).scan().entries) == 1


def test_discipline_with_unfinished_work_is_not_removed(bio):
    queue_of(bio.key).add_link("https://example.com/a")
    at = open_page(SETTINGS, **{"in": bio.key})
    button(at, "Remove from this computer").click().run()
    assert len(disciplines()) == 2 and "not finished" in words(at)


def test_only_discipline_cannot_be_removed(ready):  # noqa: F811
    assert not [b for b in open_page(SETTINGS).button if b.label.startswith("Remove from")]


def test_discipline_can_be_renamed(bio):
    at = open_page(SETTINGS)
    field(at.text_input, "Name on this computer").input("Security")
    button(at, "Save name").click().run()
    assert [d.name for d in disciplines()] == ["Security", "Biology"]


def test_empty_folder_for_an_added_discipline_is_not_made_into_cybersecurity(bio, tmp_path):
    (tmp_path / "empty").mkdir()
    at = open_page(SETTINGS, **{"in": bio.key})
    field(at.text_input, "Folder on this computer").input(str(tmp_path / "empty"))
    button(at, "Use this folder").click().run()
    assert load_settings(bio.key).folder == bio.path and list((tmp_path / "empty").iterdir()) == []
    assert "Add a discipline" in words(at)


def test_first_folder_chosen_may_be_a_shared_discipline(tmp_path, app_env):  # noqa: F811
    folder = tmp_path / "shared-bio"
    folder.mkdir()
    Store.create(folder, "Biology", BIOLOGY, {})
    at = open_page(SETTINGS)
    field(at.text_input, "Folder on this computer").input(str(folder))
    button(at, "Use this folder").click().run()
    assert (load_settings().name, load_settings().folder) == ("Biology", folder)


def test_saving_the_same_folder_again_keeps_a_changed_name(bio):
    save_settings(load_settings(bio.key).model_copy(update={"name": "Life sciences"}))
    button(open_page(SETTINGS, **{"in": bio.key}), "Use this folder").click().run()
    assert load_settings(bio.key).name == "Life sciences"


def test_name_follows_a_switch_back_to_cybersecurity(tmp_path, app_env):  # noqa: F811
    for name, profile in (("bio", BIOLOGY), ("news", None)):
        (tmp_path / name).mkdir()
        Store.create(tmp_path / name, name, profile, {})
        at = open_page(SETTINGS)
        field(at.text_input, "Folder on this computer").input(str(tmp_path / name))
        button(at, "Use this folder").click().run()
    assert load_settings().name == "Cybersecurity"


def test_steps_show_where_the_folder_would_go(ready):  # noqa: F811
    text = words(open_page(SETTINGS))
    assert "1. " in text and str(ready.path.parent) in text and "Suggest topics" in text


def test_a_name_alone_means_a_folder_next_to_the_present_one(ready):  # noqa: F811
    at = open_page(SETTINGS)
    fill(at, "track_sea")
    assert str(ready.path.parent / "track_sea") in words(at) and not at.error
    button(at, "Add discipline").click().run()
    assert not at.exception and Store.open(ready.path.parent / "track_sea").name == "Marine biology"


def test_folder_that_cannot_be_made_says_which_one_is_missing(ready, tmp_path):  # noqa: F811
    at = open_page(SETTINGS)
    field(at.text_input, "Folder for the new discipline").input(str(tmp_path / "nowhere" / "sea")).run()
    assert str(tmp_path / "nowhere") in at.error[0].value


def test_new_folder_typed_at_the_top_is_sent_to_the_right_place(ready, tmp_path):  # noqa: F811
    at = open_page(SETTINGS)
    field(at.text_input, "Folder on this computer").input(str(tmp_path / "sea"))
    button(at, "Use this folder").click().run()
    assert "Add a discipline" in at.error[0].value and load_settings().folder == ready.path
