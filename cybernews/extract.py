"""Turning downloaded pages and PDFs into plain text."""

import io
import re
import warnings
from dataclasses import dataclass, field, replace
from datetime import date
from urllib.parse import urldefrag, urljoin, urlsplit

from pypdf import PdfReader

with warnings.catch_warnings():
    # It warns that a proxy package is missing. This app never downloads with it.
    warnings.filterwarnings("ignore", message="SOCKS support in urllib3")
    import trafilatura

MIN_WORDS = 80
PAGE_MARKER = re.compile(r"\[page \d+\]")


class TooLittleText(Exception):
    """There is not enough text to summarize."""

    def __init__(self):
        super().__init__("Very little text could be read from this source. You can paste the text instead.")


class Unreadable(Exception):
    """The file is damaged or of a kind that cannot be read."""


@dataclass(frozen=True)
class Extracted:
    text: str
    title: str | None = None
    publisher: str | None = None
    published_on: date | None = None
    related_documents: list[str] = field(default_factory=list)


def extract(body: bytes, content_type: str, url: str | None) -> Extracted:
    kind = content_type.split(";")[0].strip().lower()
    if body.lstrip()[:5] == b"%PDF-" or kind == "application/pdf":
        found = _from_pdf(body)
    elif kind in ("", "text/html", "application/xhtml+xml"):
        found = _from_html(body, url)
    elif kind.startswith("text/"):
        found = Extracted(text=body.decode("utf-8", errors="replace"))
    else:
        raise Unreadable(f"This kind of file cannot be read: {kind}.")
    if len(PAGE_MARKER.sub("", found.text).split()) < MIN_WORDS:
        raise TooLittleText
    return replace(
        found,
        text=_repaired(found.text),
        title=_repaired(found.title),
        publisher=_repaired(found.publisher),
        related_documents=[_repaired(d) for d in found.related_documents],
    )


def _repaired(text: str | None) -> str | None:
    """Some PDFs hold halves of characters, which cannot be saved."""
    return text and text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _from_pdf(body: bytes) -> Extracted:
    try:
        reader = PdfReader(io.BytesIO(body))
        pages = [page.extract_text() or "" for page in reader.pages]
    except Exception as e:  # pypdf raises many kinds of error for damaged or locked files
        raise Unreadable("This PDF could not be read. It may be damaged or password protected.") from e
    text = "\n\n".join(f"[page {n}]\n{text.strip()}" for n, text in enumerate(pages, 1))
    return Extracted(text=text)  # titles stored in PDFs are often wrong, so the models read it instead


def _from_html(body: bytes, url: str | None) -> Extracted:
    page = trafilatura.load_html(body)
    if page is None:
        raise TooLittleText
    related = _standards_documents(page, url)
    found = trafilatura.bare_extraction(
        body,
        url=url,
        with_metadata=True,
        include_comments=False,
        # Only dates the page states: an unknown date is better than a guess.
        date_extraction_params={"extensive_search": False, "original_date": True},
    )
    if found is None:
        raise TooLittleText
    return Extracted(
        text=found.text or "",
        title=found.title,
        publisher=found.sitename,
        published_on=_date(found.date),
        related_documents=related,
    )


def _standards_documents(page, url: str | None) -> list[str]:
    links = []
    for link in page.iter("a"):
        try:
            address = urldefrag(urljoin(url or "", link.get("href") or "")).url
            is_pdf = urlsplit(address).path.lower().endswith(".pdf")
        except ValueError:
            continue
        label = " ".join(link.itertext())
        if is_pdf and address.startswith("http") and "standard" in f"{address} {label}".lower():
            links.append(address)
    return list(dict.fromkeys(links))


def _date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None
