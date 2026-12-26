"""Telling links from searches, and recognizing the same link twice."""

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

TRACKING = {"shem", "fbclid", "gclid"}
DEFAULT_PORTS = {"http": 80, "https": 443}


@dataclass(frozen=True)
class ParsedLine:
    kind: Literal["link", "search", "invalid"]
    text: str


def parse_lines(text: str) -> list[ParsedLine]:
    lines = [line.strip() for line in text.lstrip("\ufeff").splitlines()]
    return [ParsedLine(_kind(line), line) for line in lines if line]


def is_link(text: str) -> bool:
    return _kind(text.strip()) == "link"


def _kind(line: str) -> Literal["link", "search", "invalid"]:
    if not re.fullmatch(r"https?://\S+", line, re.IGNORECASE):
        return "search"
    try:
        canonical_url(line)
        return "link" if urlsplit(line).hostname else "invalid"
    except ValueError:  # for example https://bad[.]com, written that way so nobody clicks it
        return "invalid"


def is_apple_news(url: str | None) -> bool:
    return bool(url) and is_link(url) and urlsplit(url).hostname == "apple.news"


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    if parts.port and parts.port != DEFAULT_PORTS.get(scheme):
        host = f"{host}:{parts.port}"
    query = "&".join(p for p in parts.query.split("&") if p and not _is_tracking(p))
    return urlunsplit((scheme, host, parts.path.rstrip("/"), query, ""))


def _is_tracking(parameter: str) -> bool:
    name = parameter.split("=", 1)[0].lower()
    return name in TRACKING or name.startswith("utm_")
