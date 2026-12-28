"""Small helpers shared by the Streamlit pages."""

import os
import re
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import streamlit as st

from . import fetch
from .index import Index
from .jobs import JobQueue
from .llm import BadModelOutput, ModelInfo, OllamaLLM, OllamaUnavailable
from .models import Profile
from .settings import Settings, data_dir, disciplines, load_settings, model_problems
from .store import FolderUnavailable, NewerFormat, NotUsable, Store

RETRY_SECONDS = 30  # how long to leave an embedding model alone after it failed
AI_NOTICE = "Summaries are written by AI and can be wrong, even when the models agree."


def plain(text: str) -> str:
    """Show text from the web exactly as written, with no links, images or formatting."""
    text = re.sub(r"([\\`*_{}\[\]()#+\-.!|$~:<>])", r"\\\1", " ".join(text.split()))
    # An invisible character stops addresses, which may be malicious, from turning into links.
    return re.sub(r"(?i)(:(?=\\?/\\?/)|www(?=\\\.))", "\\1\u2060", text)


CHOOSE = "Choose dates"
PERIODS = {"Any time": None, "Past month": 31, "Past 6 months": 183, "Past year": 366, CHOOSE: None}


def choose_dates(box) -> tuple[date | None, date | None]:
    """A period in the given box, with a from and to date below it if the user wants to choose them."""
    name = box.selectbox("Dates", list(PERIODS))
    if name != CHOOSE:
        return date.today() - timedelta(days=PERIODS[name]) if PERIODS[name] else None, None
    limits = {"min_value": date(1970, 1, 1), "max_value": date(2100, 1, 1)}
    from_box, to_box, _ = st.columns([1, 1, 2])
    return from_box.date_input("From", None, **limits), to_box.date_input("To", None, **limits)


def with_chosen(options: list, key: str) -> list:
    """The options of a widget, with what is chosen in it. Streamlit forgets a choice that is no longer an option."""
    chosen = st.session_state.get(key) or []
    return list(dict.fromkeys([*options, *(chosen if isinstance(chosen, list) else [chosen])]))


def open_file(path: Path) -> None:
    """In the program that this computer uses for such files. The app and its user are on the same computer."""
    if sys.platform == "win32":
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def entries(number: int) -> str:
    return f"{number} {'entry' if number == 1 else 'entries'}"


def get_llm(host: str) -> OllamaLLM:
    return OllamaLLM(host)


@st.cache_data(ttl=15, show_spinner=False)
def installed_models(host: str) -> list[ModelInfo] | None:
    """None if Ollama is not running."""
    try:
        return get_llm(host).list_models()
    except (OllamaUnavailable, BadModelOutput):
        return None


@st.cache_data(ttl=3600, max_entries=200, show_spinner="Searching by meaning...")
def query_vector(host: str, model: str, text: str) -> list[float]:
    return get_llm(host).embed(model, [text], "query")[0]


def meaning_of(settings: Settings, text: str) -> list[float] | None:
    """None if there is no embedding model or it cannot be used now."""
    if not settings.embedding_model or not text.strip():
        return None
    model, failed_at = st.session_state.get("meaning_failed", (None, 0))
    if model == settings.embedding_model and time.monotonic() - failed_at < RETRY_SECONDS:
        return None  # it may be busy, and every click would wait for it again
    try:
        return query_vector(settings.ollama_host, settings.embedding_model, text.strip())
    except (OllamaUnavailable, BadModelOutput):
        st.session_state.meaning_failed = settings.embedding_model, time.monotonic()
        return None


@st.cache_data(ttl=3600, max_entries=500, show_spinner=False)
def original_address(url: str) -> str:
    return fetch.original_address(url)


def current() -> Settings:
    """The settings of the discipline that this browser tab shows. The address may name it, as links to entries do."""
    state = st.session_state
    try:
        settings = load_settings(st.query_params.get("in") or state.get("discipline"))
    except KeyError:
        st.query_params.pop("in", None)
        settings = load_settings()
        st.warning(f"That discipline is not on this computer. This is {plain(settings.name)}.")
    state.discipline = settings.key
    return settings


def _own_file(name: str) -> Path:
    # Not looked up again: what a page does must reach the discipline that it was drawn for.
    return data_dir(st.session_state.get("discipline") or current().key) / name


def get_queue() -> JobQueue:
    return JobQueue(_own_file("queue.sqlite"))


def entry_address(id: str) -> str:
    return f"/?entry={id}" + (f"&in={st.session_state.discipline}" if len(disciplines()) > 1 else "")


def category(profile: Profile | None, plural: bool = False) -> str:
    """What this discipline calls the kinds of things that entries are about."""
    return profile.category_label if profile else "Attack types" if plural else "Attack type"


def note_names(text: str) -> list[str]:
    names: dict[str, str] = {}
    for name in filter(None, (" ".join(n.split()) for n in text.splitlines())):
        names.setdefault(name.lower(), name)
    return list(names.values())


def get_index() -> Index:
    return Index(_own_file("index.sqlite"))


def setup_missing(settings: Settings) -> list[str]:
    missing = [] if settings.folder else ["Choose a shared folder."]
    return missing + [p for p in model_problems(settings, []) if "not installed" not in p]


def open_store(settings: Settings) -> Store:
    """Open the collection, or explain the problem and stop the page."""
    if settings.folder is None:
        st.info("Choose a shared folder in Settings to get started.")
        st.stop()
    try:
        return Store.open(settings.folder)
    except FolderUnavailable:
        st.error(
            f"The shared folder is not available: {plain(str(settings.folder))}\n\n"
            "Check that Google Drive is running and signed in, or choose the folder again in Settings. "
            "On Linux, check the tool that connects the folder to Google Drive, such as rclone or Insync."
        )
    except (NotUsable, NewerFormat) as e:
        st.error(str(e))
    st.stop()
