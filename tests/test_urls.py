import pytest

from cybernews.urls import canonical_url, parse_lines

NOTES = """Tell me the latest news about card skimmers

https://www.bbc.com/news/articles/cm879zv1v791o?shem=aimgspe,i3ppal,
https://cyber.org/initiatives/standards
"""


def test_parse_lines_separates_links_from_searches():
    assert [p.kind for p in parse_lines(NOTES)] == ["search", "link", "link"]


def test_parse_lines_keeps_the_text():
    parsed = parse_lines(NOTES)
    assert parsed[0].text == "Tell me the latest news about card skimmers"
    assert parsed[2].text == "https://cyber.org/initiatives/standards"


def test_text_that_mentions_a_link_is_a_search():
    assert parse_lines("what is https://example.com about")[0].kind == "search"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://www.bbc.com/news/articles/x?shem=aimgspe,i3ppal,", "https://www.bbc.com/news/articles/x"),
        ("HTTPS://Example.com/a/?utm_source=z&id=2#top", "https://example.com/a?id=2"),
        ("https://example.com/r.pdf?", "https://example.com/r.pdf"),
        ("https://example.com/?fbclid=1&gclid=2", "https://example.com"),
        ("https://example.com:443/a", "https://example.com/a"),
        ("https://example.com/a%20b?q=x%20y", "https://example.com/a%20b?q=x%20y"),
    ],
)
def test_canonical_url(raw, expected):
    assert canonical_url(raw) == expected


@pytest.mark.parametrize("bad", ["https://evil[.]com/x", "https://example.com:99999/", "https://example.com:port/a", "https:///a"])
def test_malformed_addresses_are_marked_invalid(bad):
    assert parse_lines(bad)[0].kind == "invalid"
