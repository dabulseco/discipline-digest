import streamlit as st

from cybernews import runner, ui
from cybernews.jobs import ACTIVE, ADDS_ENTRY, Job
from cybernews.settings import load_settings
from cybernews.urls import canonical_url, is_link, parse_lines

STATES = {
    "waiting": ":material/schedule: Waiting",
    "reading": ":material/download: Reading",
    "summarizing": ":material/edit_note: Writing drafts",
    "merging": ":material/merge: Writing the final summary",
    "done": ":material/check_circle: Done",
    "needs_attention": ":material/error: Needs attention",
}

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


def retry(id: str) -> None:
    queue.retry(id)
    runner.start_in_background()


def use_text(id: str) -> None:
    if (text := st.session_state[f"text_{id}"]).strip():
        queue.attach_text(id, text)
        runner.start_in_background()


def show(job: Job) -> None:
    with st.container(border=True):
        st.markdown(f"**{ui.plain(job.label)}**")
        st.caption(STATES[job.state])
        if job.message:
            st.text(job.message)
        stuck = job.state == "needs_attention"
        can_paste = stuck and job.kind in ADDS_ENTRY
        if can_paste:
            st.text_area("Paste the text instead", key=f"text_{job.id}", height=100)
        if stuck or job.state == "waiting":
            with st.container(horizontal=True):
                if can_paste:
                    st.button("Use this text", key=f"use_{job.id}", on_click=use_text, args=(job.id,))
                if stuck:
                    st.button("Retry", key=f"retry_{job.id}", on_click=retry, args=(job.id,))
                st.button("Remove", key=f"remove_{job.id}", on_click=queue.remove, args=(job.id,))
        if job.related_documents:
            st.markdown("This page links to standards documents. Add them too?")
            chosen = [u for u in job.related_documents if st.checkbox(ui.plain(u), key=f"{job.id}_{u}")]
            if st.button("Add selected", key=f"related_{job.id}", disabled=not chosen):
                add_links(chosen)
                queue.set_related(job.id, [u for u in job.related_documents if u not in chosen])
                st.rerun()


def busy() -> bool:
    return any(j.state in ACTIVE or j.state == "waiting" for j in queue.all())


was_busy = busy()


@st.fragment(run_every=3 if was_busy else None)
def progress() -> None:
    if was_busy and not busy():
        st.rerun()  # stop refreshing
    jobs = [j for j in queue.all() if j.kind != "brief"]  # briefs have a page of their own
    if not jobs:
        return
    st.header("Progress")
    stopped = any(j.state != "done" and j.state != "needs_attention" for j in jobs) and not runner.is_running()
    if stopped:
        if any(j.state in ACTIVE for j in jobs):
            st.info("Processing was interrupted. Choose Process now to pick up where it left off.")
        st.button("Process now", icon=":material/play_arrow:", on_click=runner.start_in_background)
    unfinished = [j for j in reversed(jobs) if j.state != "done"]
    for job in [*unfinished, *[j for j in jobs if j.state == "done"][:10]]:
        show(job)


progress()
