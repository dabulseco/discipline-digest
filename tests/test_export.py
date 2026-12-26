import csv
import io
import json
import re

import pytest

from cybernews.export import brief_markdown, entries_csv, entries_json
from cybernews.models import Brief, BriefPoint, BriefSource, Topic
from tests.conftest import NOW, make_entry, make_request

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


def make_brief(**changes):
    source = BriefSource(
        number=1, entry_id="2026-12-25-a1b2c3d4", event=1, title="An outage", kind="news", publisher="Example News",
        published_on=None, url="https://example.com/a", overview="O", facts=[],
    )  # fmt: skip
    values = dict(
        created_at=NOW,
        sections={
            "what_happened": [BriefPoint(text="A portal failed.", cites=[1, 4])],
            "patterns": [],
            "gaps": [BriefPoint(text="Costs.", problems=["No source cited"])],
        },
        sources=[source],
        draft_models=["m1"],
        failed_models=[],
        primary_model="m1",
        read_in_groups=False,
    )
    return Brief(**{**make_request(["2026-12-25-a1b2c3d4"]).model_dump(), **values, **changes})


def test_brief_as_markdown():
    text = brief_markdown(make_brief())
    assert text.startswith("# Attacks on schools\n") and "2026-12-25" in text
    assert "Briefs are written by AI and can be wrong. Check each point against its sources before you use it." in text
    assert "## What happened\n\n- A portal failed. [1][4]\n" in text and "Patterns" not in text
    assert "- Costs. **(Check: No source cited)**" in text
    assert "1. Example News, date unknown. [An outage](<https://example.com/a>)" in text


@pytest.mark.parametrize("url", ["javascript:alert(1)", "https://example.com/> [x](javascript:alert(1))", None])
def test_web_text_in_markdown_stays_text(url):
    brief = make_brief()
    brief.sources[0].title, brief.sources[0].url = "<b>[x](javascript:alert(1))", url
    brief.sections["what_happened"][0].text = "<script>x</script> ![i](https://example.com/t.png)"
    text = re.sub(r"\\.", "", brief_markdown(brief))  # a backslash makes the next character plain text
    for active in ("<b>", "<script>", "](javascript", "![i]", "> ["):
        assert active not in text, active


def test_addresses_and_marks_in_a_brief_stay_plain_text():
    from cybernews.export import _text

    assert _text("See https://bad.example and www.bad.example") == r"See https\://bad.example and www\.bad.example"
    assert _text("Write to a@bad.example") == r"Write to a\@bad.example"
    assert [_text(t) for t in ("# Big", "- x", "+ x", "12. x", "3) x")] == [r"\# Big", r"\- x", r"\+ x", r"12\. x", r"3\) x"]
    assert [_text(t) for t in ("---", "~~~ x", "--- x")] == [r"\---", r"\~~~ x", r"\--- x"]
    assert _text("Version 1.2 - fine: yes") == "Version 1.2 - fine: yes"
