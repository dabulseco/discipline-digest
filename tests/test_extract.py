from datetime import date
from pathlib import Path

import pytest

from cybernews.extract import Extracted, TooLittleText, Unreadable, extract

FIXTURES = Path(__file__).parent / "fixtures"
WORDS = "The college restored its systems from offline backups after the attack ended. " * 5


def pdf(*pages: str) -> bytes:
    """A minimal PDF with one line of text per page."""
    n = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {n} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, text in enumerate(pages):
        stream = f"BT /F1 8 Tf 10 700 Td ({text}) Tj ET"
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * i} 0 R "
            "/Resources << /Font << /F1 3 0 R >> >> >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out, offsets = "%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{body}\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010} 00000 n \n" for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF"
    return out.encode()


def fixture(name):
    return (FIXTURES / name).read_bytes()


def test_article_text_and_details():
    found = extract(fixture("article.html"), "text/html; charset=utf-8", "https://example.com/a")
    assert (found.title, found.publisher, found.published_on) == (
        "Example State portal outage",
        "Example News",
        date(2026, 12, 20),
    )
    assert "No grades were lost" in found.text and "college\u2019s" in found.text
    assert "Footer menu" not in found.text


def test_pdf_text_has_page_markers():
    text = extract(pdf(WORDS, "Second page. " + WORDS), "application/pdf", None).text
    assert text.index("[page 1]") < text.index("[page 2]") < text.index("Second page")


def test_pdf_is_recognized_despite_a_wrong_content_type():
    assert "[page 1]" in extract(pdf(WORDS, WORDS), "application/octet-stream", None).text


def test_page_markers_do_not_count_as_text():
    with pytest.raises(TooLittleText):
        extract(pdf(*[""] * 60), "application/pdf", None)


def test_damaged_pdf_is_explained():
    with pytest.raises(Unreadable):
        extract(b"%PDF-1.4 nonsense", "application/pdf", None)


def test_other_file_types_are_refused():
    with pytest.raises(Unreadable):
        extract(b"\x89PNG....", "image/png", "https://example.com/a.png")


def test_cookie_notice_is_not_summarized():
    with pytest.raises(TooLittleText):
        extract(fixture("cookie.html"), "text/html", "https://example.com/")


def test_standards_overview_lists_linked_pdf():
    found = extract(fixture("standards.html"), "text/html", "https://example.org/standards")
    assert found.related_documents == ["https://example.org/files/K-12%20Standards_1.0.pdf"]


def test_ordinary_article_has_no_related_documents():
    assert extract(fixture("article.html"), "text/html", "https://example.com/a").related_documents == []


def test_a_year_in_the_text_is_not_mistaken_for_a_date():
    html = fixture("standards.html").replace(b"</main>", b"<p>Copyright 2026 Example. First released in August 2021.</p></main>")
    assert extract(html, "text/html", "https://example.org/standards").published_on is None


def test_broken_characters_in_a_pdf_are_replaced(monkeypatch):
    monkeypatch.setattr("cybernews.extract._from_pdf", lambda body: Extracted(text=f"{WORDS * 2} \ud835 \ud83d\ude00", title="a\udc00"))
    found = extract(b"%PDF-", "application/pdf", None)
    assert found.text.encode("utf-8") and found.text.endswith("\ufffd \U0001f600") and found.title == "a\ufffd"
