"""Several disciplines in one app: each keeps to itself."""

import json
from types import SimpleNamespace

import pytest

from cybernews import runner
from cybernews.jobs import JobQueue
from cybernews.settings import (
    Settings,
    add_discipline,
    app_dir,
    data_dir,
    disciplines,
    load_settings,
    remember,
    remove_discipline,
    save_settings,
)
from cybernews.store import Store
from tests.conftest import FakeLLM
from tests.test_extract import WORDS

MODELS = {"draft_models": ["m1", "m2", "m3"], "primary_model": "m1"}


@pytest.fixture
def two(tmp_path, monkeypatch):
    """Cybersecurity and Biology, each with an empty collection."""
    folders = {"main": tmp_path / "news", "bio": tmp_path / "bio"}
    stores = {}
    for name, folder in folders.items():
        folder.mkdir()
        stores[name] = Store.create(folder, name)
    save_settings(Settings(folder=folders["main"], **MODELS))
    key = add_discipline("Biology", folders["bio"], notes=["BioNews"])
    llm = FakeLLM()
    monkeypatch.setattr(runner, "_ollama", lambda host: llm)
    queues = {"main": JobQueue(data_dir("main") / "queue.sqlite"), "bio": JobQueue(data_dir(key) / "queue.sqlite")}
    return SimpleNamespace(key=key, stores=stores, queues=queues, llm=llm, folders=folders)


# Settings


def test_settings_from_before_are_the_first_discipline(tmp_path):
    old = {"folder": str(tmp_path), "drive_link": "link", "notes": ["N"], "ollama_host": "http://localhost:1", **MODELS}
    (app_dir() / "settings.json").write_text(json.dumps(old))
    s = load_settings()
    assert (s.key, s.name, s.folder, s.drive_link, s.notes) == ("main", "Cybersecurity", tmp_path, "link", ["N"])
    assert (s.draft_models, s.primary_model, s.ollama_host) == (["m1", "m2", "m3"], "m1", "http://localhost:1")
    save_settings(s)
    assert load_settings() == s and json.loads((app_dir() / "settings.before-disciplines.json").read_text()) == old


def test_each_discipline_has_its_own_folder_and_notes_and_shares_the_models(two):
    main, bio = load_settings("main"), load_settings(two.key)
    assert (main.folder, bio.folder) == (two.folders["main"], two.folders["bio"])
    assert (bio.name, bio.notes, bio.primary_model) == ("Biology", ["BioNews"], "m1")
    save_settings(bio.model_copy(update={"primary_model": "m2", "notes": ["Other"]}))
    main = load_settings("main")
    assert (main.primary_model, main.notes, main.folder) == ("m2", ["CyberNews"], two.folders["main"])


def test_last_used_discipline_opens_first(two):
    assert load_settings().key == "main"
    remember(two.key)
    assert load_settings().key == two.key
    remove_discipline(two.key)
    assert load_settings().key == "main" and [d.name for d in disciplines()] == ["Cybersecurity"]
    assert (two.folders["bio"] / "collection.json").exists()
    with pytest.raises(KeyError):
        load_settings(two.key)


def test_data_of_the_first_discipline_stays_where_it_was(two):
    assert data_dir("main") == app_dir()
    assert data_dir(two.key).parent == app_dir() / "disciplines"


# The runner


def test_work_ends_up_in_its_own_collection(two):
    two.queues["main"].add_text(f"Main. {WORDS}")
    two.queues["bio"].add_text(f"Bio. {WORDS}")
    two.queues["bio"].add_text(f"Bio too. {WORDS}")
    runner.main()
    texts = {n: sorted(s.source_text(e.id).split(".")[0] for e in s.scan().entries) for n, s in two.stores.items()}
    assert texts == {"main": ["Main"], "bio": ["Bio", "Bio too"]}


def test_disciplines_take_turns(two):
    for n in range(3):
        two.queues["bio"].add_text(f"Bio {n}. {WORDS}")
    two.queues["main"].add_text(f"Main. {WORDS}")
    runner.main()
    drafts = [u.split(".")[0].split("\n")[-1] for m, _, u in two.llm.calls if m == "m2"]
    assert drafts.index("Main") <= 1 and len(drafts) == 4


def test_missing_folder_does_not_stop_the_other_discipline(two):
    two.folders["main"].rename(two.folders["main"].with_name("gone"))
    stuck = two.queues["main"].add_text(WORDS)
    two.queues["bio"].add_text(WORDS)
    runner.main()
    assert two.queues["main"].get(stuck.id).state == "needs_attention"
    assert len(two.stores["bio"].scan().entries) == 1


def test_interrupted_work_is_resumed_in_the_right_place(two):
    job = two.queues["bio"].add_text(WORDS)
    two.queues["bio"].claim_next()
    runner.main()
    assert two.queues["bio"].get(job.id).state == "done"
    assert len(two.stores["bio"].scan().entries) == 1 and two.stores["main"].scan().entries == []


def test_work_for_another_discipline_added_meanwhile_is_done(two):
    original = two.llm.chat_json
    added = []

    def chat_json(*args):
        if not added:
            added.append(two.queues["bio"].add_text(WORDS))
        return original(*args)

    two.llm.chat_json = chat_json
    two.queues["main"].add_text(WORDS)
    runner.main()
    assert two.queues["bio"].get(added[0].id).state == "done"
