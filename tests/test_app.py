from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from cybernews import runner, ui
from cybernews.models import KeyFact, Summary
from cybernews.settings import Settings, load_settings, save_settings
from tests.conftest import FakeLLM, make_entry
from tests.test_urls import NOTES

ROOT = Path(__file__).parent.parent
AI_NOTICE = "Summaries are written by AI and can be wrong, even when all three models agree."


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
