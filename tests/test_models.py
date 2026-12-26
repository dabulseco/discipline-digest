import re
from datetime import date

from cybernews.models import FORMAT_VERSION, Entry, new_id


def test_new_id_format():
    assert re.fullmatch(r"2026-12-25-[0-9a-f]{8}", new_id(date(2026, 12, 25)))


def test_new_ids_differ():
    assert new_id() != new_id()


def test_entry_survives_json_round_trip(sample_entry):
    assert Entry.model_validate_json(sample_entry.model_dump_json()) == sample_entry


def test_new_entry_defaults(sample_entry):
    assert (sample_entry.format_version, sample_entry.revision, sample_entry.deleted) == (FORMAT_VERSION, 1, False)
