import csv
import io
import json

import pytest

from cybernews.export import entries_csv, entries_json
from cybernews.models import Topic
from tests.conftest import NOW, make_entry

TOPICS = {"starter-ransomware": Topic(id="starter-ransomware", name="Ransomware", updated_at=NOW)}


def read(data: bytes) -> dict:
    return next(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))


@pytest.mark.parametrize("title", ["=HYPERLINK(1)", "+1", "-1", "@x", "\t=1"])
def test_csv_cells_cannot_run_as_formulas(title):
    assert read(entries_csv([make_entry(title=title)], {}))["Title"] == "'" + title


def test_csv_opens_in_excel_with_accents():
    assert entries_csv([make_entry(title="Caf\u00e9")], {}).startswith(b"\xef\xbb\xbf")


def test_csv_holds_the_whole_summary():
    row = read(entries_csv([make_entry(topic_ids=["starter-ransomware"], tags=["a", "b"])], TOPICS))
    assert (row["Topics"], row["Tags"], row["Published"]) == ("Ransomware", "a; b", "2026-12-20")
    assert (row["Key facts"], row["Lessons"]) == ("The portal was offline.", "Keep offline backups.")
    assert row["Link"] == "https://example.com/a" and row["Id"] == "2026-12-25-a1b2c3d4"


def test_json_has_topic_names_but_no_drafts():
    record = json.loads(entries_json([make_entry(topic_ids=["starter-ransomware"], title="Caf\u00e9")], TOPICS))[0]
    assert record["topics"] == ["Ransomware"] and "drafts" not in record
    assert record["title"] == "Caf\u00e9"
