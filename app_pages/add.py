import streamlit as st

from app_pages import progress
from cybernews import runner, ui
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


by_link, by_file, by_text = st.tabs(["Links", "File", "Paste text"])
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


progress.show(lambda job: job.kind != "brief")  # briefs have a page of their own
