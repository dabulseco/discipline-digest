import io
import re
import zipfile
from xml.etree import ElementTree

import pytest

from cybernews.documents import as_html, as_word, file_name
from cybernews.models import BriefPoint
from tests.conftest import make_brief

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
SUMMARY = [BriefPoint(text="Portals failed.", cites=[1]), BriefPoint(text="It cost 99.", cites=[1], problems=["Check 99"])]


def word(brief):
    """The paragraphs of the Word file as (style, text), and the addresses that it links to."""
    with zipfile.ZipFile(io.BytesIO(as_word(brief))) as file:
        parts = {n: ElementTree.fromstring(file.read(n)) for n in file.namelist()}
    body = parts["word/document.xml"]
    paragraphs = [
        (p.find(f"{W}pPr/{W}pStyle").get(f"{W}val"), "".join(t.text or "" for t in p.iter(f"{W}t")))
        for p in body.iter(f"{W}p")
    ]
    addresses = {r.get("Id"): r.get("Target") for r in parts["word/_rels/document.xml.rels"]}
    links = [addresses[i] for h in body.iter(f"{W}hyperlink") if (i := h.get(f"{R}id"))]
    marks = {b.get(f"{W}name") for b in body.iter(f"{W}bookmarkStart")}
    assert {a for h in body.iter(f"{W}hyperlink") if (a := h.get(f"{W}anchor"))} <= marks
    return paragraphs, links


def test_word_file_holds_the_whole_brief():
    paragraphs, links = word(make_brief(executive_summary=SUMMARY))
    assert paragraphs[0] == ("Title", "Attacks on schools")
    headings = [text for style, text in paragraphs if style == "Heading1"]
    assert headings == ["Executive summary", "What happened", "Gaps in the collection", "Sources"]
    assert ("Normal", "Portals failed. [1] It cost 99. [1] (Check: Check 99)") in paragraphs  # one paragraph
    assert ("ListBullet", "A portal failed. [1]") in paragraphs and links == ["https://example.com/a"]
    with zipfile.ZipFile(io.BytesIO(as_word(make_brief()))) as file:  # otherwise Word opens it in an old mode
        assert b'compatibilityMode' in file.read("word/settings.xml")
    assert any("written by AI" in text for _, text in paragraphs)


def test_web_page_holds_the_whole_brief():
    page = as_html(make_brief(executive_summary=SUMMARY)).decode("utf-8")
    assert page.index("Executive summary") < page.index("What happened") < page.index("Sources")
    assert '<a href="#source-1">[1]</a>' in page and 'id="source-1"' in page
    assert '<a href="https://example.com/a">An outage</a>' in page


@pytest.mark.parametrize("url", ["javascript:alert(1)", 'https://example.com/"><script>x</script>', None])
def test_web_text_stays_text(url):
    brief = make_brief()
    brief.title = "<script>t</script>"
    brief.sources[0].title, brief.sources[0].url = "<img src=x>", url
    brief.sections["what_happened"][0].text = "<b>bold</b> & \x0b\ud835 https://bad.example"
    page = as_html(brief).decode("utf-8")
    assert not re.search(r"<script|<img|<b>|href=.javascript|<a [^>]*bad.example", page) and "&lt;b&gt;" in page
    paragraphs, links = word(brief)
    assert not [x for x in links if not x.startswith("https://example.com/")]
    assert any(text.startswith("<b>bold</b> & ") for _, text in paragraphs)


@pytest.mark.parametrize(
    "title, name",
    [
        ("Attacks on schools", "Attacks on schools v1"),
        ('What: "now"? a/b\\c*', "What now a b c v1"),
        ("...", "v1"),
        ("word " * 40, "word word word word word word word word word word word word word word word word v1"),
    ],
)
def test_file_name_starts_like_the_record(title, name):
    brief = make_brief(title=title)
    assert file_name(brief) == f"{brief.id} {name}"


def test_file_name_has_room_for_a_written_title():
    title = "Cyberattacks on Educational Institutions and the Rise of AI-Driven Threats"
    assert title in file_name(make_brief(title=title))


def test_points_outside_the_summary_have_their_own_heading():
    brief = make_brief(sections={"other_points": [BriefPoint(text="A detail.", cites=[1])]})
    page = as_html(brief).decode()
    assert "Other details, not in the summary" in page and "A detail." in page


def test_reports_and_guidance_are_shown():
    brief = make_brief(sections={"reports_and_guidance": [BriefPoint(text="Scams rose.", cites=[1])]})
    assert "What reports and guidance say" in as_html(brief).decode()
    assert any("What reports and guidance say" in text for _, text in word(brief)[0])
