from pathlib import Path

import streamlit as st
from pydantic import ValidationError

from app_pages import disciplines
from app_pages.disciplines import FOLDER_PROBLEMS
from cybernews import notes, runner, ui
from cybernews.llm import CLOUD_LABEL, embedding_models, text_models
from cybernews.pipeline import COMFORTABLE_CONTEXT
from cybernews.settings import (
    FIRST,
    Settings,
    app_dir,
    is_drive_folder_link,
    model_problems,
    save_settings,
    suggest_folders,
)
from cybernews.store import FolderUnavailable, NewerFormat, NotUsable, Store, collection_id, inspect_folder


def has_profile(folder: Path) -> bool:
    try:
        return Store.open(folder).profile is not None
    except (FolderUnavailable, NotUsable, NewerFormat):
        return False


settings = ui.current()
st.title("Settings")
missing = ui.setup_missing(settings)
if missing:
    st.info("**To finish setting up:**\n" + "\n".join(f"- {m}" for m in missing))

st.header(f"This discipline: {ui.plain(settings.name)}")
with st.container(horizontal=True, vertical_alignment="bottom"):
    name = " ".join(st.text_input("Name on this computer", settings.name, max_chars=60, width=300).split())
    if st.button("Save name", disabled=not name):
        save_settings(settings.model_copy(update={"name": name}))
        st.rerun()
    disciplines.remove(settings)

st.subheader("Shared folder")
st.caption("Everyone who uses the same Google Drive folder shares one collection.")
link = st.text_input(
    "Google Drive folder link (optional)",
    value=settings.drive_link or "",
    placeholder="https://drive.google.com/drive/folders/...",
)
link = link.strip()
if link and not is_drive_folder_link(link):
    st.warning("That does not look like a Google Drive folder link.")
elif link:
    st.link_button("Open in browser", link, icon=":material/open_in_new:")
    st.markdown(
        "1. If the folder was shared with you, choose **Organize**, then **Add shortcut**, then **My Drive**.\n"
        "2. Wait for it to appear in Google Drive on this computer.\n"
        "3. Copy its location into the box below."
    )
folder_text = st.text_input(
    "Folder on this computer",
    value=str(settings.folder or ""),
    help="Mac: right-click the folder, hold Option and choose Copy as Pathname. "
    "Windows: right-click the folder and choose Copy as path. "
    "Linux: open a terminal in the folder and copy what `pwd` shows.",
)
if suggestions := suggest_folders():
    st.caption("Google Drive on this computer:")
    for suggestion in suggestions:
        st.code(str(suggestion), language=None)

if st.button("Use this folder", type="primary"):
    folder = disciplines.folder_from(folder_text)
    state = inspect_folder(folder) if folder.is_absolute() else "missing"
    if state == "missing" and settings.folder:
        st.error(
            f"{FOLDER_PROBLEMS[state]} This box only changes where {ui.plain(settings.name)} is kept. "
            "For a new collection, use Add a discipline further down."
        )
    elif state in FOLDER_PROBLEMS:
        st.error(FOLDER_PROBLEMS[state])
    elif other := disciplines.overlap(folder, settings.key):
        st.error(f"That folder is used by {ui.plain(other)}, or one is inside the other. Choose a separate folder.")
    elif state == "empty" and settings.key != FIRST:
        st.error("That folder is empty. To start a new collection, use Add a discipline below.")
    elif (
        settings.folder
        and (current := collection_id(settings.folder))
        and current != collection_id(folder)
        and any(j.state != "done" for j in ui.get_queue().all())
    ):
        st.error(
            "Some work for the collection you use now is not finished. Let it finish, or remove it on the Add and Briefs "
            "pages, before you switch."
        )
    else:
        try:
            was_about_something_else = bool(settings.folder and has_profile(settings.folder))
            opened = Store.create(folder, folder.name) if state == "empty" else Store.open(folder)
        except (FolderUnavailable, NotUsable, NewerFormat) as e:
            st.error(ui.plain(str(e)))
        else:
            valid_link = link if is_drive_folder_link(link) else None
            changes = {"folder": folder, "drive_link": valid_link}
            if not settings.folder or collection_id(settings.folder) != collection_id(folder):
                if opened.profile:
                    changes["name"] = opened.name
                elif was_about_something_else:
                    changes["name"] = Settings().name
            save_settings(settings.model_copy(update=changes))
            st.session_state.folder_saved = "created" if state == "empty" else "opened"
            st.rerun()

if saved := st.session_state.pop("folder_saved", None):
    st.success(f"Collection {saved}.")
if settings.folder:
    st.info(
        "Using Google Drive? Open the folder at drive.google.com and make sure `collection.json` is there. "
        "The app cannot check this for you."
    )

if notes.available():
    st.subheader("Notes")
    with st.form("notes"):
        written = st.text_area(
            "Notes to check, one name per line",
            "\n".join(settings.notes),
            help="The name of a note is its first line. The Add page looks for new links in these notes and never changes them.",
        )
        if st.form_submit_button("Save notes", type="primary"):
            settings = settings.model_copy(update={"notes": ui.note_names(written)})
            save_settings(settings)
            st.toast("Notes saved.")

st.header("Models")
st.caption("Used for every discipline.")
installed = ui.installed_models(settings.ollama_host)
if installed is None:
    st.error("Ollama is not running. Open the Ollama app, or run `ollama serve`, then choose Check again.")
    if st.button("Check again"):
        ui.installed_models.clear()
        st.rerun()
else:
    for problem in model_problems(settings, installed):
        if "not installed" in problem:
            st.warning(ui.plain(problem))
    finders = {m.name: m for m in embedding_models(installed)}
    if settings.embedding_model and settings.embedding_model not in finders:
        st.warning(f"{ui.plain(settings.embedding_model)} is not installed in Ollama, so only words are searched.")
    show_all = st.toggle("Show all text models", help="Includes models made for one purpose, such as reading scans.")
    models = {m.name: m for m in text_models(installed, show_all)}
    if not models:
        st.warning("No suitable models are installed. Install one from ollama.com, then choose Check again.")
    elif len(models) < 3:
        st.info(f"Only {len(models)} suitable installed. The app works with fewer than three, with less to compare.")
    chosen = dict.fromkeys([*settings.draft_models, settings.primary_model])
    small = [n for n in chosen if n in models and (models[n].context_length or 0) < COMFORTABLE_CONTEXT]
    if small:
        st.info(f"Can only read a little at a time, so long sources will lose some detail: {ui.plain(', '.join(small))}")
    st.caption(f"Models marked “{CLOUD_LABEL}” run on Ollama’s servers. The others run here.")
    names = list(models)

    def choose(label: str, current: str | None, **options):
        return st.selectbox(
            label,
            names,
            index=names.index(current) if current in names else None,
            format_func=lambda n: models[n].label,
            placeholder="Choose a model",
            **options,
        )

    with st.form("models"):
        saved_drafts = [*settings.draft_models, None, None, None]
        drafts = [choose(f"Draft model {n + 1}", saved_drafts[n]) for n in range(3)]
        primary = choose("Primary model", settings.primary_model, help="Combines the drafts. It can also write one.")
        finder_names = [None, *finders]
        finder = st.selectbox(
            "Embedding model (optional)",
            finder_names,
            index=finder_names.index(settings.embedding_model) if settings.embedding_model in finders else 0,
            format_func=lambda n: finders[n].label if n else "None: search by words only",
            help="Finds entries by meaning, even if they use different words. These are small models made for this purpose.",
        )
        together = st.checkbox(
            "Run the draft models at the same time",
            value=settings.run_together,
            help="Faster, but needs enough memory for all of them at once.",
        )
        if st.form_submit_button("Save models", type="primary"):
            try:
                changed = Settings.model_validate(
                    settings.model_dump()
                    | {
                        "draft_models": [d for d in drafts if d],
                        "primary_model": primary,
                        "embedding_model": finder,
                        "run_together": together,
                    }
                )
            except ValidationError:
                st.error("Choose a different model for each draft.")
            else:
                if changed.draft_models and changed.primary_model:
                    save_settings(changed)
                    st.toast("Models saved.")
                    if finder and finder != settings.embedding_model:
                        runner.start_in_background()  # prepares the entries there already are
                    if missing:
                        st.rerun()
                else:
                    st.error("Choose at least one draft model and a primary model.")

disciplines.add(settings)

if settings.folder:
    try:
        problems = ui.get_index().sync(Store.open(settings.folder))
    except (FolderUnavailable, NotUsable, NewerFormat) as e:
        st.error(ui.plain(str(e)))
    else:
        if problems:
            st.header("Files that need a look")
            st.caption("Nothing is deleted automatically. A file that is still syncing will clear up by itself.")
            for p in problems:
                st.text(f"{p.path.name}: {p.detail}")

st.caption(f"Settings, the queue and logs are kept on this computer in {ui.plain(str(app_dir()))}")
