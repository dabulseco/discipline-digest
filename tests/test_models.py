import re
from datetime import date

from cybernews.models import FORMAT_VERSION, Entry, Extraction, new_id


def test_new_id_format():
    assert re.fullmatch(r"2026-12-25-[0-9a-f]{8}", new_id(date(2026, 12, 25)))


def test_new_ids_differ():
    assert new_id() != new_id()


def test_entry_survives_json_round_trip(sample_entry):
    assert Entry.model_validate_json(sample_entry.model_dump_json()) == sample_entry


def test_new_entry_defaults(sample_entry):
    assert (sample_entry.format_version, sample_entry.revision, sample_entry.deleted) == (FORMAT_VERSION, 1, False)


def test_sloppy_model_answers_are_tidied():
    e = Extraction.model_validate(
        {
            "title": "T",
            "kind": "News article",
            "publisher": "",
            "published_on": "December 2026",
            "tags": None,
            "summary": {"overview": "o", "lessons": None, "key_facts": [{"statement": "s", "passage": None}]},
        }
    )
    assert (e.kind, e.publisher, e.published_on, e.tags) == ("other", None, None, [])
    assert (e.summary.lessons, e.summary.key_facts[0].passage) == ([], "")


def test_models_are_not_asked_to_judge_themselves():
    assert "passage_found" not in str(Extraction.model_json_schema())


def test_models_are_asked_for_several_facts_but_fewer_are_accepted():
    facts = Extraction.model_json_schema()["$defs"]["Summary"]["properties"]["key_facts"]
    assert facts["minItems"] == 3
    assert Extraction(title="T", kind="news", summary={"overview": "o"}).summary.key_facts == []


def test_time_without_a_zone_is_read_as_utc(sample_entry):
    data = sample_entry.model_dump(mode="json") | {"created_at": "2026-12-25T12:00:00", "updated_at": "2026-12-25T12:00:00"}
    entry = Entry.model_validate(data)
    assert entry.created_at == entry.updated_at == sample_entry.created_at


def test_entry_from_plan_1_opens(sample_entry):
    data = sample_entry.model_dump(mode="json", exclude={"incident_suggestions", "not_same_event"})
    assert Entry.model_validate(data) == sample_entry
