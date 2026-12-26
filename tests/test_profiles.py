"""What a collection is about, and how that changes the instructions to the models."""

import json
import re

import pytest

from cybernews import prompts, runner
from cybernews.llm import BadModelOutput
from cybernews.models import Profile, Topic
from cybernews.profiles import InSubject, suggest_topics
from cybernews.store import NewerFormat, Store
from tests.conftest import NOW, FakeLLM
from tests.test_disciplines import two  # noqa: F401
from tests.test_extract import WORDS

BIOLOGY = Profile(subject="biology and the life sciences", category_label="Research area")
TOPICS = [Topic(id="t", name="Genetics", updated_at=NOW)]
EVERY = [
    prompts.draft_system(TOPICS), prompts.combine_system(TOPICS), prompts.merge_system(TOPICS), prompts.SAME_EVENT,
    prompts.brief_draft(), prompts.brief_combine(), prompts.brief_merge(), prompts.brief_summary(),
]  # fmt: skip


def test_profile_is_kept_in_the_collection(tmp_path):
    made = Store.create(tmp_path, "Biology", BIOLOGY, {"Genetics": "Genes.", "A/B: tests?": ""})
    opened = Store.open(tmp_path)
    assert made.profile == opened.profile == BIOLOGY and opened.name == "Biology"
    assert {(t.name, t.description) for t in opened.topics()} == {("Genetics", "Genes."), ("A/B: tests?", "")}


def test_older_app_refuses_a_collection_with_a_profile(tmp_path):
    """It would take everything for cybersecurity."""
    Store.create(tmp_path, "Biology", BIOLOGY, {})
    details = json.loads((tmp_path / "collection.json").read_text())
    assert details["format_version"] == 2
    (tmp_path / "collection.json").write_text(json.dumps(details | {"format_version": 3}))
    with pytest.raises(NewerFormat):
        Store.open(tmp_path)


def test_cybersecurity_collection_is_as_before(tmp_path):
    store = Store.create(tmp_path, "News")
    details = json.loads((tmp_path / "collection.json").read_text())
    assert store.profile is None and set(details) == {"format_version", "id", "name"} and details["format_version"] == 1


def test_damaged_profile_is_not_taken_for_cybersecurity(tmp_path):
    from cybernews.store import NotUsable

    Store.create(tmp_path, "Biology", BIOLOGY, {})
    details = json.loads((tmp_path / "collection.json").read_text())
    (tmp_path / "collection.json").write_text(json.dumps(details | {"profile": {"subject": 4}}))
    with pytest.raises(NotUsable):
        Store.open(tmp_path)


@pytest.mark.parametrize("system", EVERY, ids=range(len(EVERY)))
def test_no_instruction_about_cybersecurity_is_left_for_another_subject(system):
    text = prompts.for_subject(system, BIOLOGY).replace("attack_types", "")
    left = re.findall(r"\w*(?:cyber|attack|hack|ransom|phish|breach|botnet|sector does)\w*", text, re.IGNORECASE)
    assert left == []


def test_instructions_name_the_subject_and_the_category():
    text = prompts.for_subject(prompts.draft_system(TOPICS), BIOLOGY)
    assert "a knowledge base about biology and the life sciences" in text and "research area" in text and "Genetics" in text
    assert "a knowledge base about biology and the life sciences" in prompts.for_subject(prompts.brief_summary(), BIOLOGY)


def test_topic_names_are_never_reworded():
    topics = [Topic(id="t", name="Panic attack", updated_at=NOW)]
    assert "in this list: Panic attack." in prompts.for_subject(prompts.draft_system(topics), BIOLOGY)


def test_each_collection_is_read_with_its_own_instructions(two):  # noqa: F811
    details = two.folders["bio"] / "collection.json"
    details.write_text(json.dumps(json.loads(details.read_text()) | {"format_version": 2, "profile": BIOLOGY.model_dump()}))
    two.llm.max_chars = None
    two.queues["main"].add_text(f"Main. {WORDS}")
    two.queues["bio"].add_text(f"Bio. {WORDS}")
    runner.main()
    systems = {"Main" if "Main." in u else "Bio": s for m, s, u in two.llm.calls if m == "m2"}
    main_topics = [t for t in two.stores["main"].topics() if t.status != "merged"]
    assert systems["Main"] == prompts.draft_system(main_topics)  # letter for letter
    assert "biology and the life sciences" in systems["Bio"] and "cybersecurity" not in systems["Bio"].split("in this list")[0]


def test_topics_can_be_suggested():
    class Suggests(FakeLLM):
        def chat_json(self, model, system, user, schema, num_ctx):
            assert "marine biology" in user
            rows = [{"name": " Coral  reefs ", "description": "Reefs: life."}, {"name": "coral reefs"}, {"name": ""}]
            return schema.model_validate({"topics": rows})

    assert suggest_topics(Suggests(), "m1", "marine biology") == {"Coral reefs": "Reefs: life."}


def test_wrapped_model_does_everything_else_as_before():
    llm = FakeLLM()
    assert InSubject(llm, BIOLOGY).list_models() == llm.models
    llm.embed_fails = True
    with pytest.raises(BadModelOutput):
        InSubject(llm, BIOLOGY).embed("e1", ["x"], "query")


def test_every_reworded_passage_is_still_in_the_instructions():
    """Otherwise a change to the cybersecurity wording would quietly reach other subjects."""
    assert [p for p in prompts.IN_GENERAL if not any(p in system for system in EVERY)] == []


def test_other_subjects_get_dates_for_seasons_and_only_close_standards():
    text = prompts.for_subject(prompts.brief_draft(), BIOLOGY)
    assert '"this summer"' in text and "teaches the very thing" in text
