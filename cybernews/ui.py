"""Small helpers shared by the Streamlit pages."""

import re

import streamlit as st

from .index import Index
from .jobs import JobQueue
from .llm import BadModelOutput, ModelInfo, OllamaLLM, OllamaUnavailable
from .settings import Settings, app_dir, model_problems
from .store import FolderUnavailable, NewerFormat, NotUsable, Store

AI_NOTICE = "Summaries are written by AI and can be wrong, even when the models agree."


def plain(text: str) -> str:
    """Show text from the web exactly as written, with no links, images or formatting."""
    text = re.sub(r"([\\`*_{}\[\]()#+\-.!|$~:<>])", r"\\\1", " ".join(text.split()))
    # An invisible character stops addresses, which may be malicious, from turning into links.
    return re.sub(r"(?i)(:(?=\\?/\\?/)|www(?=\\\.))", "\\1\u2060", text)


def get_llm(host: str) -> OllamaLLM:
    return OllamaLLM(host)


@st.cache_data(ttl=15, show_spinner=False)
def installed_models(host: str) -> list[ModelInfo] | None:
    """None if Ollama is not running."""
    try:
        return get_llm(host).list_models()
    except (OllamaUnavailable, BadModelOutput):
        return None


@st.cache_data(ttl=3600, max_entries=200, show_spinner=False)
def query_vector(host: str, model: str, text: str) -> list[float]:
    return get_llm(host).embed(model, [text], "query")[0]


def meaning_of(settings: Settings, text: str) -> list[float] | None:
    """None if there is no embedding model or it cannot be used now."""
    if not settings.embedding_model or not text.strip():
        return None
    try:
        return query_vector(settings.ollama_host, settings.embedding_model, text.strip())
    except (OllamaUnavailable, BadModelOutput):
        return None


def get_queue() -> JobQueue:
    return JobQueue(app_dir() / "queue.sqlite")


def get_index() -> Index:
    return Index(app_dir() / "index.sqlite")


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
            "Check that Google Drive is running and signed in, or choose the folder again in Settings."
        )
    except (NotUsable, NewerFormat) as e:
        st.error(str(e))
    st.stop()
