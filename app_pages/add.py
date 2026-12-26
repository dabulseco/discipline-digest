from concurrent.futures import ThreadPoolExecutor

import streamlit as st

from app_pages import progress
from cybernews import notes, runner, ui
from cybernews.settings import load_settings
from cybernews.urls import canonical_url, is_link, parse_lines

settings = load_settings()
queue = ui.get_queue()

st.title("Add")
if missing := ui.setup_missing(settings):
    st.info("Finish setting up in Settings first.\n" + "\n".join(f"- {m}" for m in missing))
    st.stop()


def count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def add_links(urls: list[str], clear: str | None = None) -> None:
    for url in urls:
        queue.add_link(url)
    runner.start_in_background()
    if clear:
        st.session_state[clear] = ""


def add_text() -> None:
    url = st.session_state.pasted_url.strip()
    if url and not is_link(url):
        st.session_state.bad_url = True
    elif st.session_state.pasted.strip():
        queue.add_text(st.session_state.pasted, url or None)
        runner.start_in_background()
        st.session_state.pasted = st.session_state.pasted_url = ""


def preview(text: str, key: str, clear: str | None = None) -> None:
    lines = parse_lines(text)
    if not lines:
        return
    links = list({canonical_url(x.text): x.text for x in lines if x.kind == "link"}.values())
    searches = [x.text for x in lines if x.kind == "search"]
    st.markdown(f"Found {count(len(links), 'link', 'links')} and {count(len(searches), 'search', 'searches')}.")
    if invalid := [x.text for x in lines if x.kind == "invalid"]:
        st.warning("These addresses are not valid and will not be added:")
        for address in invalid:
            st.text(address)
    index = ui.get_index()
    for url in links:
        st.text(url + ("  (already in the collection)" if index.has_url(canonical_url(url)) else ""))
    if searches:
        st.info("Web search is coming in a later version. These lines will not be added:")
        for search in searches:
            st.text(search)
    if links:
        label = f"Add {count(len(links), 'link', 'links')}"
        st.button(label, key=key, type="primary", on_click=add_links, args=(links, clear))


def check_notes() -> None:
    """Remember the links in the note, and where the ones from Apple News lead."""
    state = st.session_state
    for name in ("note_links", "note_problems"):
        state.pop(name, None)
    try:
        links, state.note_problems = notes.read_links(settings.notes)
    except notes.NotesProblem as e:
        state.note_problems = [str(e)]
        return
    with ThreadPoolExecutor(max_workers=8) as pool:
        state.note_links = list(zip(links, pool.map(ui.original_address, [x.url for x in links])))


def add_from_notes(links: list[notes.NoteLink]) -> None:
    for link in links:
        queue.add_link(link.url, link.title)
    runner.start_in_background()
    st.session_state.pop("note_links", None)
    st.toast(f"{count(len(links), 'link', 'links')} added.")


def from_notes() -> None:
    if not settings.notes:
        st.info("Enter the names of the notes to check in Settings.")
        return
    st.caption(
        f"Reads the links in these notes in the Notes app: {ui.plain(', '.join(settings.notes))}. Nothing in Notes is changed. "
        "Choose other notes in Settings."
    )
    st.button("Check Notes for new links", icon=":material/sync:", on_click=check_notes)
    for problem in st.session_state.get("note_problems", []):
        st.warning(ui.plain(problem))
    if (found := st.session_state.get("note_links")) is None:
        return
    index, waiting = ui.get_index(), {canonical_url(j.url) for j in queue.all() if j.url and j.state != "done"}

    def is_known(*addresses: str) -> bool:
        return any(index.has_url(a) or a in waiting for a in map(canonical_url, addresses))

    new = [link for link, original in found if not is_known(link.url, original)]
    if known := len(found) - len(new):
        st.markdown(f"{count(known, 'link is', 'links are')} already in the collection or being added.")
    if not new:
        st.info("No new links in your notes.")
        return
    chosen = [x for x in new if st.checkbox(ui.plain(x.title or x.url), True, key=f"note_{x.url}")]
    label = f"Add {count(len(chosen), 'link', 'links')}"
    st.button(label, key="add_notes", type="primary", disabled=not chosen, on_click=add_from_notes, args=(chosen,))


names = ["Links", "File", "Paste text", *(["Notes"] if notes.available() else [])]
by_link, by_file, by_text, *by_note = st.tabs(names)
with by_link:
    preview(st.text_area("Links, one per line", key="lines", height=160), "add_lines", clear="lines")
with by_file:
    file = st.file_uploader("A PDF, or a text file with one link per line", type=["pdf", "txt"])
    if file and file.name.lower().endswith(".pdf"):
        if st.button("Add PDF", type="primary"):
            queue.add_pdf(file.getvalue(), file.name)
            runner.start_in_background()
            st.toast("PDF added.")
    elif file:
        preview(file.getvalue().decode("utf-8", errors="replace"), "add_file")
with by_text:
    st.caption("For pages that cannot be read automatically.")
    st.text_input("Where it came from (optional link)", key="pasted_url")
    st.text_area("Text of the article", key="pasted", height=200)
    st.button("Add text", type="primary", on_click=add_text)
    if st.session_state.pop("bad_url", False):
        st.error("Enter a full link that starts with https://, or leave that box empty.")
for tab in by_note:
    with tab:
        from_notes()


progress.show(lambda job: job.kind != "brief")  # briefs have a page of their own
