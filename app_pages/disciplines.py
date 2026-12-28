"""Choosing, adding and removing disciplines. Shown above the pages and on the Settings page."""

from contextlib import suppress
from pathlib import Path

import streamlit as st
from pydantic import ValidationError

from cybernews import notes, ui
from cybernews.llm import BadModelOutput, ModelMissing, OllamaUnavailable
from cybernews.models import Profile
from cybernews.profiles import suggest_topics, unique_topics
from cybernews.settings import Settings, add_discipline, disciplines, load_settings, remember, remove_discipline
from cybernews.store import FolderUnavailable, NewerFormat, NotUsable, Store, collection_id, inspect_folder

FOLDER_PROBLEMS = {
    "missing": "That folder does not exist. Check the path and that Google Drive is running. "
    "On Linux, check the tool that connects the folder to Google Drive, such as rclone or Insync.",
    "not_writable": "The app cannot save files in that folder. If it is shared with you, ask for Editor access.",
    "incomplete": "That folder has part of a collection. If it is still syncing, wait and try again. "
    "If setting it up was interrupted, empty the folder and try again.",
    "other_files": "That folder has other files in it. Choose an empty folder, or one that already holds a collection.",
}


def picker(settings: Settings) -> bool:
    """True if another discipline was chosen just now."""
    names = {d.key: d.name for d in disciplines()}
    if len(names) < 2:
        return False
    # A new widget for each discipline, so that it always shows the one on the screen.
    chosen = st.selectbox(
        "Discipline", list(names), list(names).index(settings.key), format_func=names.get, key=f"discipline_{settings.key}", width=300
    )
    if chosen == settings.key:
        return False
    switch(chosen)
    return True


def switch(key: str) -> None:
    """Nothing chosen or typed for one discipline is carried over to another."""
    st.session_state.clear()
    st.query_params.clear()
    st.session_state.discipline = key
    remember(key)


def folder_from(text: str) -> Path:
    return Path(text.strip().strip("\"'")).expanduser()


def overlap(folder: Path, except_key: str | None = None) -> str | None:
    """The name of another discipline that has this folder, a folder in it or the one around it."""
    path, id = folder.resolve(), collection_id(folder)
    for d in disciplines():
        if d.key == except_key or not d.folder:
            continue
        other = d.folder.resolve()
        if path == other or other in path.parents or path in other.parents or (id and id == collection_id(d.folder)):
            return d.name
    return None


def topics_from(text: str) -> dict[str, str]:
    lines = [line.partition(":") for line in text.splitlines()]
    return unique_topics([(name, description) for name, _, description in lines])


def add(settings: Settings) -> None:
    st.header("Add a discipline")
    st.caption("A separate collection with its own folder, topics, briefs and notes. It uses the same models.")
    beside = settings.folder.parent if settings.folder else None
    where = f" The app makes the folder in `{beside}`, next to the one you use now." if beside else ""
    st.markdown(
        f"1. Type a name for the new folder below, such as `track_biology`, and press Return.{where} "
        "For another place, type the full path. If a colleague shared a discipline with you, type the path of its folder.\n"
        "2. Fill in the boxes that appear: a name, the subject and a category label.\n"
        "3. Choose **Suggest topics**, or type your own, and change the list as you like.\n"
        "4. Choose **Add discipline**. Its empty library opens, and you can switch disciplines at the top of every page."
    )
    typed = st.text_input(
        "Folder for the new discipline",
        placeholder="track_biology",
        help="It must be new or empty, or already hold a collection. It cannot be inside the folder of another discipline.",
        key="new_folder",
    )
    if not typed.strip():
        return
    folder = folder_from(typed)
    if beside and len(folder.parts) == 1 and not folder.is_absolute():  # only a name
        folder = beside / folder
    state = inspect_folder(folder) if folder.is_absolute() else "missing"
    if name := overlap(folder):
        st.error(f"That folder is used by {ui.plain(name)}, or one is inside the other. Choose a separate folder.")
        return
    is_new = state == "missing" and folder.is_absolute() and folder.parent.is_dir() and not folder.exists()
    if is_new:
        st.caption(f"New folder: `{folder}`")
    elif not folder.is_absolute():
        st.error("Type the full path of the folder, starting from the top of the disk.")
        return
    elif state == "missing" and not folder.parent.is_dir():
        st.error(f"The app can make the new folder, but not the one it goes in, which does not exist: `{folder.parent}`")
        return
    elif state in FOLDER_PROBLEMS:
        st.error(FOLDER_PROBLEMS[state])
        return
    if state == "collection":
        try:
            shared = Store.open(folder)
        except (FolderUnavailable, NotUsable, NewerFormat) as e:
            st.error(ui.plain(str(e)))
            return
        st.info(f"This folder already holds a collection: {ui.plain(shared.name)}. Its topics and entries will be used.")
        note_names = notes_box()
        if st.button("Add discipline", type="primary"):
            done(add_discipline(shared.name, folder, notes=note_names))
        return

    name = " ".join(st.text_input("Name of the new discipline", placeholder="Biology", key="new_name").split())
    subject = st.text_input(
        "Subject",
        placeholder="biology and the life sciences",
        help="A few words that complete “a knowledge base about…”. The models are told this.",
        max_chars=200,
        key="new_subject",
    ).strip()
    label = st.text_input(
        "Category label",
        "Research area",
        help="What to sort entries by within the subject. For cybersecurity this is “Attack type”.",
        max_chars=50,
        key="new_label",
    ).strip()
    if st.button("Suggest topics", icon=":material/lightbulb:", disabled=not (subject and settings.primary_model)):
        try:
            with st.spinner("Asking the primary model..."):
                found = suggest_topics(ui.get_llm(settings.ollama_host), settings.primary_model, subject)
        except (OllamaUnavailable, ModelMissing, BadModelOutput) as e:
            st.error(f"No topics could be suggested, but you can type them. {ui.plain(str(e))}")
        else:
            st.session_state.new_topics = "\n".join(f"{n}: {d}" if d else n for n, d in found.items())
    topics = st.text_area(
        "Starter topics, one per line",
        placeholder="Genetics: Genes, inheritance and gene editing.\nEcology",
        help="You can add a colon and what the topic covers. Topics can be changed later on the Topics page.",
        height=200,
        key="new_topics",
    )
    note_names = notes_box()
    if st.button("Add discipline", type="primary", disabled=not (name and subject and label)):
        try:
            profile = Profile(subject=subject, category_label=label)
            if is_new:
                folder.mkdir()
            Store.create(folder, name, profile, topics_from(topics))
        except (OSError, ValidationError, FolderUnavailable, NotUsable) as e:
            if is_new:
                with suppress(OSError):
                    folder.rmdir()  # only if it is empty
            st.error(f"The discipline could not be set up. {ui.plain(str(e))}")
        else:
            done(add_discipline(name, folder, notes=note_names))


def notes_box() -> list[str]:
    if not notes.available():
        return []
    return ui.note_names(st.text_area("Notes with links for it, one name per line (optional)", placeholder="BioNews", key="new_notes"))


def done(key: str) -> None:
    switch(key)
    st.session_state.discipline_added = load_settings(key).name
    st.rerun()


def remove(settings: Settings) -> None:
    if len(disciplines()) < 2:
        return
    with st.popover("Remove this discipline"):
        st.markdown("Takes it off the list on this computer. Its shared folder, with everything in it, stays as it is.")
        st.button("Remove from this computer", on_click=_remove, args=(settings.key,))
    if st.session_state.pop("not_removed", False):
        st.error("Some work for this discipline is not finished. Let it finish, or remove it on the Add and Briefs pages.")


def _remove(key: str) -> None:
    if any(j.state != "done" for j in ui.get_queue().all()):
        st.session_state.not_removed = True
        return
    remove_discipline(key)
    switch(load_settings().key)
