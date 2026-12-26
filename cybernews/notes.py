"""Links kept in notes of the Notes app. Only on a Mac, and nothing in Notes is ever changed."""

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from html import unescape

from .urls import canonical_url, is_link

SECONDS = 60  # the first time, macOS asks the user for permission
SCRIPT = """
function run(argv) {
  const all = Application("Notes").notes;
  const read = n => {
    if (n.passwordProtected()) return {locked: true};
    const links = n.attachments().map(a => {
      let url = null, title = null;
      try { url = a.url(); title = a.name(); } catch (e) {}  // a photo or drawing has no address
      return {url: url, title: title};
    });
    return {body: n.body(), links: links};
  };
  return JSON.stringify(JSON.parse(argv[0]).map(name => all.whose({name: name})().map(read)));
}
"""


class NotesProblem(Exception):
    """Notes cannot be read, with what the user can do about it."""


@dataclass(frozen=True)
class NoteLink:
    url: str
    title: str | None


def available() -> bool:
    return sys.platform == "darwin"


def read_links(names: list[str]) -> tuple[list[NoteLink], list[str]]:
    """Every web link in the notes with these names, once, and what is wrong with any of the notes."""
    if not names:
        return [], []
    command = ["osascript", "-l", "JavaScript", "-e", SCRIPT, json.dumps(names)]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=SECONDS)
    except subprocess.TimeoutExpired as e:
        raise NotesProblem("Notes did not answer. If macOS is asking for permission, allow it and try again.") from e
    if "-1743" in done.stderr:
        raise NotesProblem(
            "macOS does not allow this app to read Notes. In System Settings, open Privacy & Security, then Automation, "
            "and turn on Notes for the program that you start this app from, such as Terminal."
        )
    try:
        if done.returncode:
            raise ValueError
        found = json.loads(done.stdout)
    except ValueError as e:
        raise NotesProblem("The notes could not be read. Open the Notes app, then try again.") from e
    problems, readable = [], []
    for name, same_name in zip(names, found):
        if not same_name:
            problems.append(f"There is no note called {name} in the Notes app on this Mac.")
        if any(n.get("locked") for n in same_name):
            problems.append(f"The note {name} is locked. Unlock it in Notes, then try again.")
        readable += [n for n in same_name if not n.get("locked")]
    links = [NoteLink(card["url"], card["title"]) for n in readable for card in n["links"] if card["url"]]
    links += [NoteLink(url, None) for n in readable for url in _addresses(n["body"])]
    unique: dict[str, NoteLink] = {}
    for link in links:
        if is_link(link.url):
            unique.setdefault(canonical_url(link.url), link)
    return list(unique.values()), problems


def _addresses(body: str) -> list[str]:
    """Links in the text, whether or not the address itself is shown."""
    linked = re.findall(r"""<a\s[^>]*?href=["']?([^"'\s>]+)""", body, re.IGNORECASE)
    shown = re.sub(r"<[^>]+>", " ", re.sub(r"<a\s.*?</a>", " ", body, flags=re.IGNORECASE | re.DOTALL))
    typed = [u.rstrip(".,;:!?)]}'\"") for u in re.findall(r"https?://\S+", unescape(shown), re.IGNORECASE)]
    return [*map(unescape, linked), *typed]


def open_in_apple_news(url: str) -> None:
    """There the user is signed in and can copy the text."""
    subprocess.Popen(["open", "-b", "com.apple.news", url])
