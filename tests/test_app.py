import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from cybernews import briefs, notes, runner, ui
from cybernews.edits import apply_edits
from cybernews.incidents import join
from cybernews.models import BriefRequest, KeyFact, Summary
from cybernews.settings import Settings, load_settings, save_settings
from tests.conftest import FakeLLM, make_entry, make_request
from tests.test_store import conflict, topic_conflict
from tests.test_urls import NOTES

ROOT = Path(__file__).parent.parent
AI_NOTICE = "Summaries are written by AI and can be wrong, even when the models agree."


@pytest.fixture(autouse=True)
def app_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CYBERNEWS_HOME", str(tmp_path / "app"))
    llm = FakeLLM(("m1", "m2", "m3", "big:cloud"))
    monkeypatch.setattr(ui, "get_llm", lambda host: llm)
    ui.installed_models.clear()
    started = []
    monkeypatch.setattr(runner, "start_in_background", lambda: started.append(1))
    llm.started = started
    return llm


@pytest.fixture
def ready(store, settings):
    save_settings(settings.model_copy(update={"folder": store.path}))
    return store


def open_page(name, **query):
    at = AppTest.from_file(str(ROOT / name), default_timeout=20)
    for key, value in query.items():
        at.query_params[key] = value
    at.run()
    assert not at.exception
    return at


def words(at) -> str:
    kinds = ("title", "header", "subheader", "markdown", "caption", "text", "error", "warning", "info", "success")
    return "\n".join(str(e.value) for kind in kinds for e in getattr(at, kind))


def button(at, label):
    return next(b for b in at.button if b.label.startswith(label))


def field(elements, label):
    return next(e for e in elements if e.label.startswith(label))


def test_first_run_opens_settings_and_names_what_is_missing():
    at = open_page("streamlit_app.py")
    assert "Settings" in at.title[0].value
    assert "shared folder" in words(at).lower() and "primary model" in words(at).lower()


def test_ready_app_opens_library(ready):
    assert "Library" in open_page("streamlit_app.py").title[0].value


def test_stopped_ollama_is_explained(app_env):
    app_env.running = False
    assert "Ollama is not running" in words(open_page("app_pages/settings.py"))


def test_same_draft_model_twice_is_refused():
    at = open_page("app_pages/settings.py")
    for label in ("Draft model 1", "Draft model 2", "Primary model"):
        field(at.selectbox, label).select("m1")
    button(at, "Save models").click().run()
    assert "different model" in words(at)
    assert load_settings().draft_models == []


def test_models_are_saved_and_cloud_is_labelled():
    at = open_page("app_pages/settings.py")
    box = field(at.selectbox, "Draft model 1")
    assert "big:cloud (cloud: article text leaves this computer)" in box.options
    for label, model in (("Draft model 1", "m1"), ("Draft model 2", "m2"), ("Draft model 3", "m3"), ("Primary", "m2")):
        field(at.selectbox, label).select(model)
    button(at, "Save models").click().run()
    assert not at.exception
    assert (load_settings().draft_models, load_settings().primary_model) == (["m1", "m2", "m3"], "m2")


def test_folder_with_other_files_is_refused(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "taxes.xlsx").write_text("x")
    at = open_page("app_pages/settings.py")
    field(at.text_input, "Folder on this computer").input(str(folder))
    button(at, "Use this folder").click().run()
    assert "other files" in words(at) and load_settings().folder is None


def test_new_folder_asks_the_user_to_check_drive(tmp_path):
    folder = tmp_path / "news"
    folder.mkdir()
    at = open_page("app_pages/settings.py")
    field(at.text_input, "Folder on this computer").input(f'"{folder}"')
    button(at, "Use this folder").click().run()
    assert not at.exception
    assert load_settings().folder == folder and (folder / "collection.json").exists()
    assert "collection.json" in words(at) and "cannot check this" in words(at)


def test_pasted_notes_are_previewed_then_queued(ready, app_env):
    at = open_page("app_pages/add.py")
    field(at.text_area, "Links").input(NOTES).run()
    assert "2 links" in words(at) and "1 search" in words(at)
    assert "Web search is coming in a later version" in words(at)
    button(at, "Add 2 links").click().run()
    assert not at.exception
    assert len(ui.get_queue().all()) == 2 and app_env.started


def test_job_that_needs_attention_can_be_fixed(ready):
    queue = ui.get_queue()
    job = queue.add_link("https://example.com/a")
    queue.set_state(job.id, "needs_attention", "This site does not allow automated reading.")
    at = open_page("app_pages/add.py")
    assert "does not allow automated reading" in words(at)
    assert button(at, "Retry") and button(at, "Remove")
    field(at.text_area, "Paste the text").input("The text")
    button(at, "Use this text").click().run()
    assert ui.get_queue().get(job.id).state == "waiting"


def test_linked_standards_are_offered_unticked(ready):
    queue = ui.get_queue()
    job = queue.add_link("https://example.com/standards")
    queue.set_related(job.id, ["https://example.com/k12.pdf"])
    queue.set_state(job.id, "done")
    at = open_page("app_pages/add.py")
    box = field(at.checkbox, "https")
    assert box.value is False
    box.check().run()
    button(at, "Add selected").click().run()
    assert "https://example.com/k12.pdf" in [j.url for j in ui.get_queue().all()]


def test_add_page_without_setup_points_to_settings():
    assert "Settings" in words(open_page("app_pages/add.py"))


def test_entry_shows_everything_behind_the_summary(ready):
    summary = Summary(
        overview="An overview.",
        key_facts=[
            KeyFact(statement="Fact one", passage="passage one", passage_found=True, page=3),
            KeyFact(statement="Fact two", passage="passage two", passage_found=False),
        ],
        lessons=["A lesson"],
        disagreements=["m1 said 4, m2 said 5"],
    )
    entry = make_entry(summary=summary)
    entry.drafts[0].output.summary.key_facts[0].passage_found = True
    ready.save_new(entry, "The full source text.")
    at = open_page("app_pages/library.py", entry=entry.id)
    shown = words(at)
    for expected in ("An overview", "Fact one", "passage one", "page 3", "Fact two", "A lesson", "The full source text."):
        assert expected in shown, expected
    assert "m1 said 4" in shown and "m1" in shown
    assert shown.count("Passage not found in source") == 1
    assert AI_NOTICE in shown


def test_web_text_is_never_treated_as_formatting(ready):
    title = "<script>alert(1)</script> ![x](https://example.com/t.png) $a$ :red[b]"
    entry = make_entry(title=title, url="javascript:alert(1)")
    ready.save_new(entry, "text")
    at = open_page("app_pages/library.py", entry=entry.id)
    assert ui.plain(title) in words(at)
    assert "![x]" not in words(at) and "javascript:" not in words(at)
    assert not any(m.allow_html for m in at.markdown)


def test_library_lists_and_searches(ready):
    ready.save_new(make_entry("2026-12-25-aaaaaaaa"), "skimmer")
    ready.save_new(make_entry("2026-12-25-bbbbbbbb", title="Other", canonical_url="https://example.com/b"), "text")
    at = open_page("app_pages/library.py")
    assert len(at.dataframe[0].value) == 2
    field(at.text_input, "Search").input("skimmer").run()
    assert list(at.dataframe[0].value["Title"]) == ["Example State portal outage"]


def test_empty_library_says_what_to_do(ready):
    assert "Add" in words(open_page("app_pages/library.py"))


def test_unavailable_folder_is_explained(ready):
    ready.path.rename(ready.path.with_name("gone"))
    assert "not available" in words(open_page("app_pages/library.py"))


@pytest.mark.parametrize("text", ["see https://bad.example.com/x now", "www.bad.example.com"])
def test_addresses_in_web_text_are_not_clickable(text):
    shown = ui.plain(text)
    assert "://" not in shown.replace("\\", "") and "www." not in shown.replace("\\", "")
    assert shown.replace("\\", "").replace("\u2060", "") == text


def test_current_job_is_listed_first(ready):
    queue = ui.get_queue()
    first, second = queue.add_link("https://example.com/1"), queue.add_link("https://example.com/2")
    queue.set_state(first.id, "reading")
    shown = words(open_page("app_pages/add.py"))
    assert shown.index(ui.plain(first.label)) < shown.index(ui.plain(second.label))


def test_interrupted_job_can_be_resumed_from_the_page(ready, app_env):
    queue = ui.get_queue()
    queue.set_state(queue.add_link("https://example.com/a").id, "summarizing")
    at = open_page("app_pages/add.py")
    assert "interrupted" in words(at).lower()
    button(at, "Process now").click().run()
    assert app_env.started


def test_malformed_address_does_not_block_the_others(ready):
    at = open_page("app_pages/add.py")
    field(at.text_area, "Links").input("https://evil[.]com/x\nhttps://example.com/a").run()
    assert not at.exception
    assert "not valid" in words(at)
    button(at, "Add 1 link").click().run()
    assert [j.url for j in ui.get_queue().all()] == ["https://example.com/a"]


def test_pasted_text_needs_a_real_link_or_none(ready):
    at = open_page("app_pages/add.py")
    field(at.text_input, "Where it came from").input("Campus newsletter")
    field(at.text_area, "Text of the article").input("A story.")
    button(at, "Add text").click().run()
    assert not at.exception and "link" in words(at) and ui.get_queue().all() == []
    assert field(at.text_area, "Text of the article").value == "A story."


def test_small_context_model_is_pointed_out(app_env):
    app_env.models[0].context_length = 8192
    save_settings(Settings(draft_models=["m1", "m2"], primary_model="m2"))
    shown = words(open_page("app_pages/settings.py"))
    assert "m1" in shown and "long sources" in shown


def test_progress_wording_fits_any_number_of_drafts(ready):
    save_settings(load_settings().model_copy(update={"draft_models": ["m1"]}))
    queue = ui.get_queue()
    job = queue.add_link("https://example.com/a")
    for state, expected in (("summarizing", "Writing drafts"), ("merging", "Writing the final summary")):
        queue.set_state(job.id, state)
        shown = words(open_page("app_pages/add.py"))
        assert expected in shown and "three" not in shown


LIBRARY = "app_pages/library.py"


def two_facts():
    facts = [KeyFact(statement=f"Fact {n}", passage=f"passage {n}", passage_found=True) for n in ("one", "two")]
    return Summary(overview="An overview.", key_facts=facts, lessons=["A lesson"])


def test_entry_can_be_corrected(ready):
    entry = make_entry(summary=two_facts())
    ready.save_new(entry, "text")
    at = open_page(LIBRARY, entry=entry.id)
    button(at, "Edit").click().run()
    field(at.text_input, "Title").input("Better title")
    field(at.text_area, "Fact 1").input("Clearer fact")
    field(at.text_area, "Fact 2").input("")
    field(at.multiselect, "Organizations").set_value(["Example State", "Acme, Inc."])
    assert "passage one" in words(at) and not any("passage" in str(a.value) for a in at.text_area)
    button(at, "Save").click().run()
    assert not at.exception
    saved = ready.load(entry.id)
    assert (saved.title, saved.revision) == ("Better title", 2)
    assert [f.statement for f in saved.summary.key_facts] == ["Clearer fact"]
    assert saved.organizations == ["Example State", "Acme, Inc."]
    assert saved.edited_fields == ["title", "organizations", "summary.key_facts"]
    assert "Edited by hand: title, organizations, key facts" in words(at)


def test_saving_without_changes_changes_nothing(ready, sample_entry):
    entry = make_entry(topic_ids=["starter-ransomware"], published_on=None, publisher=None)
    ready.save_new(entry, "text")
    at = open_page(LIBRARY, entry=entry.id)
    button(at, "Edit").click().run()
    button(at, "Save").click().run()
    assert not at.exception and ready.load(entry.id) == entry


def test_entry_needs_a_title(ready, sample_entry):
    ready.save_new(sample_entry, "text")
    at = open_page(LIBRARY, entry=sample_entry.id)
    button(at, "Edit").click().run()
    field(at.text_input, "Title").input(" ")
    button(at, "Save").click().run()
    assert "needs a title" in words(at) and ready.load(sample_entry.id).revision == 1


@pytest.mark.parametrize("choice,title", [("Save my version", "Mine"), ("Keep the other version", "Theirs")])
def test_edit_made_elsewhere_is_never_lost_silently(ready, sample_entry, choice, title):
    ready.save_new(sample_entry, "text")
    at = open_page(LIBRARY, entry=sample_entry.id)
    button(at, "Edit").click().run()
    ready.update(sample_entry.model_copy(update={"title": "Theirs", "publisher": "Their publisher"}))
    field(at.text_input, "Title").input("Mine")
    button(at, "Save").click().run()
    assert not at.exception and ready.load(sample_entry.id).title == "Theirs"
    assert "Mine" in words(at) and "Theirs" in words(at)
    button(at, choice).click().run()
    saved = ready.load(sample_entry.id)
    assert (saved.title, saved.publisher) == (title, "Their publisher")


def test_delete_can_be_undone_from_the_page(ready, sample_entry):
    ready.save_new(sample_entry, "text")
    at = open_page(LIBRARY, entry=sample_entry.id)
    button(at, "Delete").click().run()
    assert ready.load(sample_entry.id).deleted and "Deleted" in words(at) and not at.dataframe
    button(at, "Undo").click().run()
    assert not ready.load(sample_entry.id).deleted and len(at.dataframe[0].value) == 1


def test_deleted_entries_can_be_found_and_restored(ready, sample_entry):
    ready.save_new(sample_entry, "text")
    ready.set_deleted(sample_entry.id, True)
    at = open_page(LIBRARY, entry=sample_entry.id)
    field(at.selectbox, "Show").select("Deleted").run()
    assert len(at.dataframe[0].value) == 1
    button(at, "Restore").click().run()
    assert not at.exception and not ready.load(sample_entry.id).deleted


def test_dates_can_be_chosen(ready):
    ready.save_new(make_entry("2026-12-25-aaaaaaaa", title="Old", published_on=date(2025, 3, 1)), "text")
    ready.save_new(make_entry("2026-12-25-bbbbbbbb", title="New", canonical_url="https://example.com/b"), "text")
    at = open_page(LIBRARY)
    field(at.selectbox, "Dates").select("Choose dates").run()
    field(at.date_input, "From").set_value(date(2025, 1, 1))
    field(at.date_input, "To").set_value(date(2025, 12, 31)).run()
    assert list(at.dataframe[0].value["Title"]) == ["Old"]


def test_downloads_hold_only_what_is_listed(ready, monkeypatch):
    files = {}
    monkeypatch.setattr(st, "download_button", lambda label, data, file_name, **k: files.update({file_name: data}))
    ready.save_new(make_entry("2026-12-25-aaaaaaaa", title="Wanted"), "skimmer")
    ready.save_new(make_entry("2026-12-25-bbbbbbbb", title="Other", canonical_url="https://example.com/b"), "text")
    at = open_page(LIBRARY)
    field(at.text_input, "Search").input("skimmer").run()
    assert set(files) == {"cybersecurity-news.csv", "cybersecurity-news.json"}
    for make in files.values():
        assert b"Wanted" in make() and b"Other" not in make()


def test_entry_added_while_editing_does_not_undo_the_edit(ready, sample_entry):
    ready.save_new(sample_entry, "text")
    at = open_page(LIBRARY, entry=sample_entry.id)
    button(at, "Edit").click().run()
    ready.save_new(make_entry("2026-12-25-bbbbbbbb", organizations=["A new one"]), "text")
    ready.suggest_topic("Botnets")
    field(at.multiselect, "Organizations").set_value(["Acme"])
    field(at.multiselect, "Topics").set_value(["starter-ransomware"])
    button(at, "Save").click().run()
    saved = ready.load(sample_entry.id)
    assert (saved.organizations, saved.topic_ids) == (["Acme"], ["starter-ransomware"])


TOPICS_PAGE = "app_pages/topics.py"


def topic_button(at, label, topic):
    return next(b for b in at.button if b.key == f"{label}_{topic.id}")


def test_suggested_topics_come_first(ready):
    topic = ready.suggest_topic("Botnets")
    ready.save_new(make_entry(topic_ids=[topic.id, "starter-ransomware"]), "text")
    at = open_page(TOPICS_PAGE)
    shown = words(at)
    assert shown.index("Botnets") < shown.index("Ransomware") and "new" in shown
    assert "Attacks that lock or steal data" in shown.replace("\\", "") and "1 entry" in shown and "0 entries" in shown
    topic_button(at, "approve", topic).click().run()
    assert ready.resolve_topic(topic.id).status == "active"


def test_topic_can_be_renamed_and_described(ready):
    topic = ready.add_topic("Botnets")
    at = open_page(TOPICS_PAGE)
    next(t for t in at.text_input if t.key == f"name_{topic.id}").input("Bot networks")
    next(t for t in at.text_input if t.key == f"description_{topic.id}").input("Hijacked devices.")
    topic_button(at, "save", topic).click().run()
    assert not at.exception
    changed = ready.resolve_topic(topic.id)
    assert (changed.name, changed.description) == ("Bot networks", "Hijacked devices.")


def test_name_in_use_offers_to_merge(ready):
    topic = ready.add_topic("Ransom attacks")
    ready.save_new(make_entry(topic_ids=[topic.id]), "text")
    at = open_page(TOPICS_PAGE)
    next(t for t in at.text_input if t.key == f"name_{topic.id}").input("ransomware")
    topic_button(at, "save", topic).click().run()
    assert ready.resolve_topic(topic.id).name == "Ransom attacks"
    assert "already a topic called Ransomware" in words(at)
    button(at, "Merge into Ransomware").click().run()
    assert ready.resolve_topic(topic.id).name == "Ransomware"
    library = open_page(LIBRARY)
    assert list(library.dataframe[0].value["Topics"]) == ["Ransomware"]
    assert "Ransom attacks" not in field(library.multiselect, "Topic").options


def test_merging_says_what_it_affects(ready):
    topic = ready.add_topic("Ransom attacks")
    ready.save_new(make_entry(topic_ids=[topic.id]), "text")
    at = open_page(TOPICS_PAGE)
    box = next(s for s in at.selectbox if s.key == f"target_{topic.id}")
    assert topic.id not in box.options
    box.select("starter-ransomware").run()
    assert "1 entry" in topic_button(at, "merge", topic).label
    topic_button(at, "merge", topic).click().run()
    assert ready.resolve_topic(topic.id).name == "Ransomware"


def test_topic_can_be_added(ready):
    at = open_page(TOPICS_PAGE)
    field(at.text_input, "Name of the new topic").input("Botnets")
    button(at, "Add topic").click().run()
    assert not at.exception and "Botnets" in [t.name for t in ready.topics() if t.status == "active"]
    field(at.text_input, "Name of the new topic").input("botnets")
    button(at, "Add topic").click().run()
    assert "already a topic called Botnets" in words(at)


def test_entry_can_be_read_again(ready, app_env):
    linked, pasted = make_entry("2026-12-25-aaaaaaaa"), make_entry("2026-12-25-bbbbbbbb", url=None, canonical_url=None)
    for e in (linked, pasted):
        ready.save_new(e, "text")
    at = open_page(LIBRARY, entry=pasted.id)
    assert not any(b.label.startswith("Download the page") for b in at.button)
    assert button(at, "Use the saved text")
    at = open_page(LIBRARY, entry=linked.id)
    button(at, "Download the page again").click().run()
    assert not at.exception and app_env.started
    assert [(j.kind, j.entry_id) for j in ui.get_queue().all()] == [("reread_page", linked.id)]


def test_failed_reading_again_has_no_paste_box(ready, sample_entry):
    queue = ui.get_queue()
    queue.set_state(queue.add_reread(sample_entry, True).id, "needs_attention", "Blocked.")
    at = open_page("app_pages/add.py")
    assert button(at, "Retry") and button(at, "Remove")
    assert not any(a.label.startswith("Paste the text instead") for a in at.text_area)


def test_waiting_job_can_be_removed(ready):
    queue = ui.get_queue()
    first, second = queue.add_link("https://example.com/1"), queue.add_link("https://example.com/2")
    queue.claim_next()
    at = open_page("app_pages/add.py")
    assert [b.key for b in at.button if b.label == "Remove"] == [f"remove_{second.id}"]
    button(at, "Remove").click().run()
    assert [j.id for j in ui.get_queue().all()] == [first.id]


@pytest.fixture
def by_meaning(ready, app_env):
    """Two entries that can be found by meaning; only one holds the word 'campus'."""
    save_settings(load_settings().model_copy(update={"embedding_model": "e1"}))
    ready.save_new(make_entry("2026-12-25-aaaaaaaa", title="College outage"), "campus")
    ready.save_new(make_entry("2026-12-25-bbbbbbbb", title="Education breach", canonical_url="b"), "text")
    index = ui.get_index()
    index.sync(ready)
    missing = index.missing_vectors("e1")
    vectors = app_env.embed("e1", [t for _, t in missing], "document")
    index.save_vectors("e1", {id: (t, v) for (id, t), v in zip(missing, vectors)})
    ui.query_vector.clear()
    return ready


def titles(table):
    return list(table.value["Title"])


def test_word_matches_come_before_matches_by_meaning(by_meaning):
    at = open_page(LIBRARY)
    field(at.text_input, "Search").input("campus").run()
    assert "Related by meaning" in words(at)
    assert [titles(t) for t in at.dataframe] == [["College outage"], ["Education breach"]]
    field(at.text_input, "Search").input("schools").run()
    assert "Nothing has all of these words" in words(at) and len(titles(at.dataframe[0])) == 2


def test_library_works_without_an_embedding_model(by_meaning):
    save_settings(load_settings().model_copy(update={"embedding_model": None}))
    at = open_page(LIBRARY)
    field(at.text_input, "Search").input("campus").run()
    assert "by meaning" not in words(at) and len(at.dataframe) == 1


def test_stopped_ollama_still_searches_words(by_meaning, app_env):
    app_env.running = False
    at = open_page(LIBRARY)
    field(at.text_input, "Search").input("campus").run()
    assert "Only words were searched" in words(at) and titles(at.dataframe[0]) == ["College outage"]


def test_entries_not_ready_for_meaning_can_be_prepared(by_meaning, app_env):
    by_meaning.save_new(make_entry("2026-12-25-cccccccc", title="New"), "text")
    at = open_page(LIBRARY)
    assert "1 entry cannot be found by meaning yet" in words(at)
    button(at, "Prepare now").click().run()
    assert app_env.started


def test_embedding_model_can_be_chosen(ready, app_env):
    at = open_page("app_pages/settings.py")
    box = field(at.selectbox, "Embedding model")
    assert box.options == ["None: search by words only", "e1", "e2:cloud (cloud: article text leaves this computer)"]
    assert not any("e1" in o for o in field(at.selectbox, "Draft model 1").options)
    box.select("e1")
    button(at, "Save models").click().run()
    assert not at.exception and load_settings().embedding_model == "e1" and app_env.started


def test_missing_embedding_model_is_pointed_out(ready):
    save_settings(load_settings().model_copy(update={"embedding_model": "gone"}))
    assert "gone is not installed" in words(open_page("app_pages/settings.py"))


@pytest.fixture
def reports(ready):
    entries = [
        make_entry(f"2026-12-25-{x * 8}", canonical_url=x, title=f"Report {x}", published_on=date(2026, 12, n))
        for n, x in enumerate("abc", 1)
    ]
    for e in entries:
        ready.save_new(e, "text")
    return entries


def test_library_can_group_by_event(ready, reports, app_env):
    a, b, c = reports
    join(ready, a.id, b.id)
    at = open_page(LIBRARY)
    field(at.toggle, "Group by event").set_value(True).run()
    table = at.dataframe[0].value
    assert sorted(zip(table["Title"], table["Sources"])) == [("Report a", 2), ("Report c", 1)]
    button(at, "Check older entries").click().run()
    assert [j.kind for j in ui.get_queue().all()] == ["group"] and app_env.started


def test_entry_page_lists_reports_of_the_same_event(ready, reports):
    a, b, c = reports
    join(ready, a.id, b.id)
    at = open_page(LIBRARY, entry=a.id)
    button(at, "Report b").click().run()
    assert "Report b" in at.header[0].value
    button(at, "Not part of this event").click().run()
    assert not at.exception and ready.load(b.id).incident_id is None


@pytest.mark.parametrize("choice,together", [("Same event", True), ("Different event", False)])
def test_suggestion_can_be_decided_from_either_entry(ready, reports, choice, together):
    a, b, c = reports
    ready.update(b.model_copy(update={"incident_suggestions": [a.id]}))
    at = open_page(LIBRARY, entry=a.id)
    assert "may be about the same event" in words(at)
    button(at, choice).click().run()
    assert not at.exception and bool(ready.load(a.id).incident_id) == together
    assert ready.load(b.id).incident_suggestions == [] and "may be about" not in words(at)


def test_reports_can_be_joined_by_hand(ready, reports):
    a, b, c = reports
    at = open_page(LIBRARY, entry=a.id)
    field(at.selectbox, "Report of the same event").select(c.id).run()
    button(at, "Join").click().run()
    assert ready.load(a.id).incident_id == ready.load(c.id).incident_id is not None


def test_add_page_leaves_briefs_to_their_own_page(ready):
    ui.get_queue().add_brief(make_request(["e1"]))
    assert "Attacks on schools" not in words(open_page("app_pages/add.py"))


BRIEFS = "app_pages/briefs.py"
BRIEF_NOTICE = "Briefs are written by AI and can be wrong. Check each point against its sources before you use it."


def pick(at, entry):
    return next(c for c in at.checkbox if (c.key or "").endswith(entry.id))


def queued(kind="brief"):
    return [
        BriefRequest.model_validate_json(j.payload_path.read_text(encoding="utf-8"))
        for j in ui.get_queue().all()
        if j.kind == kind
    ]


@pytest.fixture
def on_topic(ready):
    entries = [
        make_entry(f"2026-12-25-{x * 8}", canonical_url=x, title=f"Report {x}", topic_ids=["starter-education-sector"])
        for x in "abc"
    ]
    for e in entries:
        ready.save_new(e, "skimmer")
    join(ready, entries[0].id, entries[1].id)
    return entries


@pytest.fixture
def written(ready, on_topic, app_env, settings):
    a, b, c = (ready.load(e.id) for e in on_topic)
    app_env.brief = {
        "what_happened": [{"text": "It hit 1,300 <b>students</b>.", "sources": [1]}],
        "gaps": [{"text": "Costs are unknown.", "sources": []}],
    }
    request = make_request(
        [a.id, b.id], excluded_ids=[c.id], title="Education", question=None, topic_id="starter-education-sector"
    )
    app_env.brief_title = "Education"
    app_env.sentences = [
        {"text": "One portal failed.", "points": [1], "sources": [1]},
        {"text": "It cost 99 dollars.", "points": [2], "sources": [1]},
    ]
    app_env.fail("m3")
    brief = briefs.write(app_env, settings, request, [a, b], lambda s: None)
    ready.save_brief(brief)
    return brief


def test_new_brief_from_a_topic(ready, on_topic, app_env):
    a, b, c = on_topic
    at = open_page(BRIEFS)
    field(at.selectbox, "Topic").select("starter-education-sector").run()
    assert "3 entries covering 2 events" in words(at) and "2 reports" in words(at)
    pick(at, b).uncheck().run()
    assert "2 entries covering 2 events" in words(at)
    button(at, "Write brief").click().run()
    assert not at.exception and app_env.started
    [request] = queued()
    assert (set(request.entry_ids), request.excluded_ids) == ({a.id, c.id}, [b.id])
    assert (request.title, request.topic_id, request.version) == ("Education sector", "starter-education-sector", 1)


def test_new_brief_from_a_question(ready, on_topic):
    at = open_page(BRIEFS)
    field(at.segmented_control, "About").set_value("A question").run()
    field(at.text_input, "What are you writing about?").input("Which report covers colleges?").run()
    field(at.checkbox, "Primary model only").check().run()
    button(at, "Write brief").click().run()
    [request] = queued()
    assert request.question == request.title == "Which report covers colleges?" and request.primary_only


def test_brief_needs_at_least_one_entry(ready, on_topic):
    at = open_page(BRIEFS)
    field(at.selectbox, "Topic").select("starter-education-sector").run()
    for e in on_topic:
        pick(at, e).uncheck()
    at.run()
    assert button(at, "Write brief").disabled


def test_library_list_becomes_a_brief(ready, on_topic):
    a, b, c = on_topic
    ready.save_new(make_entry("2026-12-25-dddddddd", canonical_url="d", title="Other"), "report")
    at = open_page("streamlit_app.py")
    field(at.text_input, "Search").input("report skimmer").run()
    button(at, "Create brief from these").click().run()
    assert not at.exception and "Briefs" in at.title[0].value
    boxes = [box for box in at.checkbox if (box.key or "").startswith("pick_")]
    assert len(boxes) == 3 and all(box.value for box in boxes)
    pick(at, c).uncheck()
    field(at.text_input, "Title").input("My title").run()
    button(at, "Write brief").click().run()
    [request] = queued()
    assert request.title == "My title" and request.own_title and set(request.entry_ids) == {a.id, b.id} and request.question == "report skimmer"
    assert set(request.excluded_ids) == {c.id, "2026-12-25-dddddddd"}  # already there, so not new later


def test_saved_brief_shows_its_evidence(ready, written):
    at = open_page(BRIEFS, brief=written.id)
    shown = words(at)
    assert "What happened" in shown and "Gaps in the collection" in shown and "Patterns" not in shown
    assert "Number not found in the cited sources: 1,300" in shown.replace("\\", "") and BRIEF_NOTICE in shown
    assert "m1, m2, m3" in shown and "did not finish: m3" in shown.replace("\\", "")
    assert "2 entries covering 1 event" in shown
    for s in written.sources:
        assert f"(/?entry={s.entry_id})" in shown
    assert "The portal was offline" in shown
    assert not any(m.allow_html for m in at.markdown) and ui.plain("<b>students</b>") in shown


def test_changed_and_deleted_sources_are_labelled(ready, written):
    first, second = written.sources
    ready.update(apply_edits(ready.load(first.entry_id), {"title": "Changed since"}))
    ready.set_deleted(second.entry_id, True)
    shown = words(open_page(BRIEFS, brief=written.id))
    assert "Source entry has changed" in shown and "Source entry was deleted" in shown
    assert "Changed since" not in shown and first.title in shown


def test_brief_can_be_refreshed(ready, written, on_topic):
    c = on_topic[2]
    topic, added = ["starter-education-sector"], written.created_at + timedelta(minutes=1)
    new = make_entry("2026-12-25-eeeeeeee", canonical_url="e", title="Brand new", topic_ids=topic, created_at=added)
    ready.save_new(new, "text")
    at = open_page(BRIEFS, brief=written.id)
    assert "1 new matching entry" in words(at)
    button(at, "Refresh").click().run()
    assert not pick(at, c).value and pick(at, new).value and "new" in pick(at, new).label
    button(at, "Write brief").click().run()
    [request] = queued()
    assert (request.series_id, request.version) == (written.series_id, 2) and request.id != written.id
    assert set(request.entry_ids) == {*written.entry_ids, new.id} and request.excluded_ids == [c.id]


def test_older_versions_stay_available(ready, written):
    later = written.model_copy(update={"id": "2026-12-26-ffffffff", "version": 2, "title": "Education again"})
    ready.save_brief(later)
    at = open_page(BRIEFS, brief=later.id)
    field(at.selectbox, "Version").select(written.id).run()
    assert at.header[0].value == "Education" and ready.brief(written.id) == written


def test_brief_in_progress_is_shown(ready, on_topic):
    queue = ui.get_queue()
    job = queue.add_brief(make_request(["x"]))
    queue.set_state(job.id, "needs_attention", "Too few models finished.")
    at = open_page(BRIEFS)
    assert "Too few models finished" in words(at) and button(at, "Retry")


def test_filters_survive_new_entries(ready):
    ready.save_new(make_entry("2026-12-25-aaaaaaaa", title="Wanted", sectors=["education"]), "text")
    ready.save_new(make_entry("2026-12-25-bbbbbbbb", title="Other", sectors=["retail"], canonical_url="b"), "text")
    at = open_page("streamlit_app.py")
    field(at.multiselect, "Sector").set_value(["education"]).run()
    assert titles(at.dataframe[0]) == ["Wanted"]
    ready.save_new(make_entry("2026-12-25-cccccccc", title="New", sectors=["banking"], canonical_url="c"), "text")
    ready.suggest_topic("Banks")
    button(at, "Create brief from these").click().run()
    assert not at.exception
    boxes = [box for box in at.checkbox if (box.key or "").startswith("pick_")]
    assert [box.key.endswith("aaaaaaaa") for box in boxes] == [True]


def test_filter_keeps_a_value_that_is_gone(ready, sample_entry):
    ready.save_new(sample_entry, "text")
    at = open_page(LIBRARY)
    field(at.multiselect, "Sector").set_value(["education"]).run()
    ready.set_deleted(sample_entry.id, True)
    at.run()
    assert not at.exception and field(at.multiselect, "Sector").value == ["education"]


def test_new_topic_does_not_lose_the_brief_being_prepared(ready, on_topic):
    at = open_page(BRIEFS)
    field(at.selectbox, "Topic").select("starter-education-sector").run()
    ready.suggest_topic("A new topic")
    late = make_entry("2026-12-25-ffffffff", canonical_url="f", title="Late", topic_ids=["starter-education-sector"])
    ready.save_new(late, "text")
    button(at, "Write brief").click().run()
    [request] = queued()
    assert set(request.entry_ids) == {e.id for e in on_topic}  # only what was on the screen


def start_conflict(ready, entry):
    ready.save_new(entry, "text")
    at = open_page(LIBRARY, entry=entry.id)
    button(at, "Edit").click().run()
    ready.update(entry.model_copy(update={"title": "Theirs"}))
    field(at.text_input, "Title").input("Mine")
    button(at, "Save").click().run()
    return at


def test_version_that_was_never_shown_is_not_replaced(ready, sample_entry):
    at = start_conflict(ready, sample_entry)
    ready.update(ready.load(sample_entry.id).model_copy(update={"title": "Third"}))
    button(at, "Save my version").click().run()
    assert not at.exception and ready.load(sample_entry.id).title == "Third" and "Third" in words(at)
    button(at, "Save my version").click().run()
    assert ready.load(sample_entry.id).title == "Mine"


def test_conflict_says_if_the_other_person_deleted_the_entry(ready, sample_entry):
    at = start_conflict(ready, sample_entry)
    ready.set_deleted(sample_entry.id, True)
    at.run()
    assert "deleted" in words(at)
    button(at, "Save my version").click().run()
    saved = ready.load(sample_entry.id)
    assert (saved.title, saved.deleted) == ("Mine", False)


@pytest.mark.parametrize("choice,title", [("Use the other version", "A's title"), ("Keep this version", "B's title")])
def test_versions_from_two_computers_can_be_compared(ready, sample_entry, choice, title):
    conflict(ready, sample_entry)
    at = open_page(LIBRARY, entry=sample_entry.id)
    assert "A's title" in words(at) and "saved on two computers" in words(at)
    button(at, choice).click().run()
    assert not at.exception and ready.load(sample_entry.id).title == title
    assert "saved on two computers" not in words(at)


def test_saved_brief_opens_while_choosing_entries(ready, written):
    at = open_page("streamlit_app.py")
    button(at, "Create brief from these").click().run()
    button(at, "Education").click().run()
    assert at.header[0].value == "Education"


def test_refresh_shows_its_progress(ready, written):
    at = open_page(BRIEFS, brief=written.id)
    button(at, "Refresh").click().run()
    button(at, "Write brief").click().run()
    assert "Progress" in words(at) and "Waiting" in words(at)


def test_changing_a_description_keeps_a_name_changed_elsewhere(ready):
    topic = ready.add_topic("Botnets")
    at = open_page(TOPICS_PAGE)
    ready.change_topic(topic.id, name="Bot networks")
    next(t for t in at.text_input if t.key == f"description_{topic.id}").input("Hijacked devices.")
    topic_button(at, "save", topic).click().run()
    changed = ready.resolve_topic(topic.id)
    assert (changed.name, changed.description) == ("Bot networks", "Hijacked devices.")


def test_old_publication_dates_can_be_edited(ready):
    entry = make_entry(published_on=date(1899, 5, 1))
    ready.save_new(entry, "text")
    at = open_page(LIBRARY, entry=entry.id)
    button(at, "Edit").click().run()
    assert not at.exception


def test_failed_folder_setup_is_explained(tmp_path, monkeypatch):
    folder = tmp_path / "news"
    folder.mkdir()
    original = Path.mkdir

    def mkdir(self, *args, **options):
        if self.name == "sources":
            raise OSError(28, "No space left on device")
        original(self, *args, **options)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    at = open_page("app_pages/settings.py")
    field(at.text_input, "Folder on this computer").input(str(folder))
    button(at, "Use this folder").click().run()
    assert not at.exception and "could not be set up" in words(at) and "No space left" in words(at)
    assert load_settings().folder is None


@pytest.mark.parametrize("choice, name", [("Keep this version", "Theirs"), ("Use the other version", "Mine")])
def test_topic_from_two_computers_can_be_settled(ready, choice, name):
    mine, _ = topic_conflict(ready)
    at = open_page("app_pages/topics.py")
    assert "two computers" in words(at) and "Mine" in words(at)
    button(at, choice).click().run()
    assert not at.exception and "two computers" not in words(at)
    assert ready.resolve_topic(mine.id).name == name


def test_event_from_two_computers_can_be_settled(ready, reports):
    a, b, _ = reports
    join(ready, a.id, b.id)
    [event] = ready.incidents()
    other = event.model_copy(update={"revision": 5, "name": "Another name"})
    (ready.path / "incidents" / f"{event.id} (1).json").write_text(other.model_dump_json(), encoding="utf-8")
    at = open_page("app_pages/library.py", entry=a.id)
    assert "two computers" in words(at) and "Another name" in words(at)
    button(at, "Use the other version").click().run()
    assert not at.exception and "two computers" not in words(at)
    assert ready.incidents()[0].name == event.name


def test_failed_search_by_meaning_is_not_repeated_at_once(by_meaning, app_env, monkeypatch):
    app_env.embed_fails = True
    calls = []
    original = app_env.embed
    monkeypatch.setattr(app_env, "embed", lambda *args: calls.append(1) or original(*args))
    at = open_page("app_pages/library.py")
    field(at.text_input, "Search").input("school").run()
    at.run()
    assert len(calls) == 1 and "Only words were searched" in words(at)
    app_env.embed_fails = False
    monkeypatch.setattr(ui, "RETRY_SECONDS", 0)
    at.run()
    assert len(calls) == 2 and "Only words were searched" not in words(at)


def test_older_matches_are_not_counted_as_new(ready, written):
    late = make_entry("2026-12-25-eeeeeeee", canonical_url="e", title="Late", topic_ids=["starter-education-sector"])
    ready.save_new(late, "text")
    at = open_page("app_pages/briefs.py", brief=written.id)
    assert "1 older entry also matches now" in words(at) and "new matching" not in words(at)


def test_points_left_out_are_mentioned(ready, written):
    assert "points were left out" not in words(open_page("app_pages/briefs.py", brief=written.id))
    ready.save_brief(written.model_copy(update={"points_left_out": True}))
    assert "points were left out" in words(open_page("app_pages/briefs.py", brief=written.id))


@pytest.mark.parametrize("state, same, switched", [("waiting", False, False), ("done", False, True), ("waiting", True, True)])
def test_folder_is_not_switched_while_something_waits_for_it(ready, tmp_path, state, same, switched):
    """What is waiting belongs to the collection that it was added to."""
    ui.get_queue().set_state(ui.get_queue().add_link("https://example.com/a").id, state)
    other = tmp_path / "other"
    if same:
        shutil.copytree(ready.path, other)
    else:
        other.mkdir()
    at = open_page("app_pages/settings.py")
    field(at.text_input, "Folder on this computer").input(str(other))
    button(at, "Use this folder").click().run()
    assert not at.exception and (load_settings().folder == other) == switched
    assert ("not finished" in words(at)) != switched


def test_entry_added_while_choosing_counts_as_new_later(ready, on_topic):
    at = open_page(BRIEFS)
    field(at.selectbox, "Topic").select("starter-education-sector").run()
    now = datetime.now(timezone.utc)
    button(at, "Write brief").click().run()
    assert queued()[0].asked_at < now


@pytest.mark.parametrize("page", ["app_pages/library.py", "app_pages/topics.py", "app_pages/settings.py"])
def test_every_page_shows_a_turning_icon_while_something_is_read(ready, page):
    queue = ui.get_queue()
    queue.add_text("The article. " * 9), queue.add_text("Another")
    queue.set_state(queue.claim_next().id, "summarizing")
    at = open_page("streamlit_app.py")
    with runner.runner_lock():
        at.switch_page(page).run()
        assert not at.exception
        [status] = at.status
        assert status.state == "running" and "Writing drafts: The article" in status.label and "1 more waiting" in status.label
    at.run()
    assert not at.status  # the runner stopped, so nothing is happening


def test_turning_icon_stays_in_sight_when_the_page_is_scrolled(ready):
    with runner.runner_lock():
        at = open_page("streamlit_app.py")
    assert len(at.bottom.status) == 1 and not at.main.status


def test_turning_icon_covers_work_that_is_not_in_the_queue(ready):
    with runner.runner_lock():
        [status] = open_page("streamlit_app.py").status
    assert "Preparing" in status.label
    assert not open_page("streamlit_app.py").status


def test_brief_page_shows_the_summary_and_opens_the_copies(ready, written, monkeypatch):
    opened = []
    monkeypatch.setattr(ui, "open_file", opened.append)
    at = open_page(BRIEFS, brief=written.id)
    assert "Executive summary" in words(at) and any("One portal failed" in m.value and "It cost 99" in m.value for m in at.markdown)
    button(at, "Save as Word and web page").click().run()
    assert not at.exception and "briefs folder" in words(at)
    button(at, "Open Word file").click().run()
    button(at, "Open web page").click().run()
    assert [p.suffix for p in opened] == [".docx", ".html"] and all(p.name.startswith(written.id) for p in opened)


def test_older_brief_says_how_to_get_a_summary(ready, written):
    ready.save_brief(written.model_copy(update={"executive_summary": []}))
    assert "no executive summary" in words(open_page(BRIEFS, brief=written.id))


def test_title_left_empty_is_written_with_the_summary(ready, on_topic):
    at = open_page("streamlit_app.py")
    button(at, "Create brief from these").click().run()
    assert field(at.text_input, "Title").value == ""
    button(at, "Write brief").click().run()
    [request] = queued()
    assert not request.own_title


@pytest.mark.parametrize(
    "changes, title, own",
    [
        ({"title": "Written before", "own_title": False}, "Education sector", False),
        ({"title": "My title", "own_title": True}, "My title", True),
        # From before titles were written with the summary.
        ({"title": "My title", "own_title": None}, "My title", True),
        ({"title": "Education sector", "own_title": None}, "Education sector", False),
        ({"title": "Selected entries", "own_title": None, "topic_id": None}, "Selected entries", False),
        ({"title": "Written before", "own_title": False, "topic_id": None}, "Selected entries", False),
    ],
)
def test_refresh_writes_a_new_title_unless_the_user_typed_it(ready, written, changes, title, own):
    ready.save_brief(written.model_copy(update=changes))
    at = open_page(BRIEFS, brief=written.id)
    button(at, "Refresh").click().run()
    button(at, "Write brief").click().run()
    [request] = queued()
    assert (request.title, request.own_title) == (title, own)


def test_brief_still_says_what_was_asked(ready, written):
    assert "Topic: Education sector" in words(open_page(BRIEFS, brief=written.id))
    ready.save_brief(written.model_copy(update={"question": "What failed?"}))
    assert f"Question: {ui.plain('What failed?')}" in words(open_page(BRIEFS, brief=written.id))


ADD = "app_pages/add.py"
APPLE_LINK, STORY = "https://apple.news/Abc", "https://example.com/story"


@pytest.fixture
def note(monkeypatch):
    """The links in the note, on a Mac."""
    links = []
    monkeypatch.setattr(notes, "available", lambda: True)
    monkeypatch.setattr(notes, "read_links", lambda names: (list(links), [f"There is no note called {n}." for n in names if n == "Gone"]))
    monkeypatch.setattr(ui, "original_address", lambda url: STORY if url == APPLE_LINK else url)
    return links


def test_new_links_in_the_note_are_offered_then_queued(ready, note, app_env):
    ready.save_new(make_entry(canonical_url="https://example.com/known", url="https://example.com/known"), "text")
    ui.get_index().sync(ready)
    known, new = "https://example.com/known?utm_source=x", "https://example.com/new"
    note += [notes.NoteLink(APPLE_LINK, "Everywhere"), notes.NoteLink(known, None), notes.NoteLink(new, None)]
    at = open_page(ADD)
    button(at, "Check Notes for new links").click().run()
    shown = words(at)
    assert not at.exception and "1 link is already" in shown and ui.get_queue().all() == []
    assert field(at.checkbox, "Everywhere").value
    field(at.checkbox, ui.plain(new)).uncheck().run()
    button(at, "Add 1 link").click().run()
    [job] = ui.get_queue().all()
    assert (job.url, job.label) == (APPLE_LINK, "Everywhere") and app_env.started
    button(at, "Check Notes for new links").click().run()  # what is waiting is not offered twice
    assert not [c for c in at.checkbox if c.label.startswith("Everywhere")]


def test_apple_news_article_already_in_the_collection_is_not_offered(ready, note):
    ready.save_new(make_entry(canonical_url=STORY, url=STORY), "text")
    ui.get_index().sync(ready)
    note.append(notes.NoteLink(APPLE_LINK, "Everywhere"))
    at = open_page(ADD)
    button(at, "Check Notes for new links").click().run()
    assert "No new links" in words(at)


def test_problem_with_notes_is_shown(ready, note, monkeypatch):
    def fail(names):
        raise notes.NotesProblem("There is no note called CyberNews.")

    monkeypatch.setattr(notes, "read_links", fail)
    at = open_page(ADD)
    button(at, "Check Notes for new links").click().run()
    assert not at.exception and "There is no note called" in words(at)


def test_notes_are_only_offered_on_a_mac(ready, monkeypatch):
    monkeypatch.setattr(notes, "available", lambda: False)
    assert not [b for b in open_page(ADD).button if "Notes" in b.label]


def test_blocked_apple_news_article_can_be_opened_there(ready, note, monkeypatch):
    opened = []
    monkeypatch.setattr(notes, "open_in_apple_news", opened.append)
    queue = ui.get_queue()
    for url in (APPLE_LINK, "https://example.com/b"):
        queue.set_state(queue.add_link(url).id, "needs_attention", "This site does not allow automated reading.")
    at = open_page(ADD)
    [found] = [b for b in at.button if b.label == "Open in Apple News"]
    found.click().run()
    assert opened == [APPLE_LINK]


def test_notes_to_check_are_chosen_in_settings(ready, note):
    assert load_settings().notes == ["CyberNews"]
    at = open_page("app_pages/settings.py")
    field(at.text_area, "Notes to check").input("CyberNews\n\n  Gone \ncybernews\n")
    button(at, "Save notes").click().run()
    assert not at.exception and load_settings().notes == ["CyberNews", "Gone"]
    assert load_settings().draft_models == ["m1", "m2", "m3"]
    note.append(notes.NoteLink("https://example.com/new", None))
    at = open_page(ADD)
    assert "CyberNews, Gone" in words(at)
    button(at, "Check Notes for new links").click().run()
    assert "There is no note called Gone" in words(at).replace("\\", "") and button(at, "Add 1 link")


def test_without_note_names_the_page_points_to_settings(ready, note):
    save_settings(load_settings().model_copy(update={"notes": []}))
    at = open_page(ADD)
    assert "in Settings" in words(at) and not [b for b in at.button if b.label.startswith("Check Notes")]


def test_notes_setting_is_only_shown_on_a_mac(ready, monkeypatch):
    monkeypatch.setattr(notes, "available", lambda: False)
    assert not [t for t in open_page("app_pages/settings.py").text_area if t.label.startswith("Notes to check")]
