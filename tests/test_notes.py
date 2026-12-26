import json
import subprocess
from types import SimpleNamespace

import pytest

from cybernews import notes
from cybernews.notes import NoteLink, NotesProblem, read_links


@pytest.fixture
def answer(monkeypatch):
    def answer(found="", error="", code=0):
        done = SimpleNamespace(returncode=code, stdout=found if isinstance(found, str) else json.dumps(found), stderr=error)
        monkeypatch.setattr(notes.subprocess, "run", lambda *a, **k: done)

    return answer


def test_links_are_found_once_however_they_are_kept(answer):
    body = (
        "<div><h1>CyberNews</h1></div><div><a href=https://apple.news/Abc>https://apple.news/Abc</a><br></div>"
        '<div>Read <a href="https://example.com/a?x=1&amp;y=2">this one</a></div><div>see https://example.com/b, and</div>'
        "<div>attacks on schools</div><div>(https://example.com/c)</div>"
    )
    cards = [{"url": "https://apple.news/Abc", "title": "Everywhere"}, {"url": "https://example.com/d", "title": None}]
    answer([{"body": body, "links": [*cards, {"url": None, "title": "a photo"}]}])
    assert read_links() == [
        NoteLink("https://apple.news/Abc", "Everywhere"),
        NoteLink("https://example.com/d", None),
        NoteLink("https://example.com/a?x=1&y=2", None),
        NoteLink("https://example.com/b", None),
        NoteLink("https://example.com/c", None),
    ]


def test_only_web_links_are_taken(answer):
    answer([{"body": '<a href="file:///etc/hosts">x</a> <a href="javascript:alert(1)">y</a>', "links": []}])
    assert read_links() == []


@pytest.mark.parametrize(
    "found, error, code, words",
    [
        ([], "", 0, "no note called CyberNews"),
        ([{"locked": True}], "", 0, "locked"),
        ("", "execution error: Not authorized to send Apple events to Notes. (-1743)", 1, "Automation"),
        ("", "something else", 1, "could not be read"),
        ("not json", "", 0, "could not be read"),
    ],
)
def test_problems_are_explained(answer, found, error, code, words):
    answer(found, error, code)
    with pytest.raises(NotesProblem, match=words):
        read_links()


def test_waiting_for_permission_too_long_is_explained(monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("osascript", 60)

    monkeypatch.setattr(notes.subprocess, "run", slow)
    with pytest.raises(NotesProblem, match="did not answer"):
        read_links()
