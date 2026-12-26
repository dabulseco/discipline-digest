"""What is being worked on. Shown by the Add and Briefs pages."""

from collections.abc import Callable

import streamlit as st

from cybernews import notes, runner, ui
from cybernews.jobs import ACTIVE, ADDS_ENTRY, Job
from cybernews.urls import is_apple_news

STATES = {
    "waiting": ":material/schedule: Waiting",
    "reading": ":material/download: Reading",
    "summarizing": ":material/edit_note: Writing drafts",
    "merging": ":material/merge: Writing the final summary",
    "done": ":material/check_circle: Done",
    "needs_attention": ":material/error: Needs attention",
}


def show(belongs: Callable[[Job], bool]) -> None:
    """Refreshes itself while there is work, then runs the whole page again to show the result."""

    def jobs() -> list[Job]:
        return [j for j in ui.get_queue().all() if belongs(j)]

    def busy() -> bool:
        return any(j.state in ACTIVE or j.state == "waiting" for j in jobs())

    was_busy = busy()

    @st.fragment(run_every=3 if was_busy else None)
    def progress() -> None:
        if was_busy and not busy():
            st.rerun()  # stop refreshing
        if current := jobs():
            show_jobs(current)

    progress()


def show_jobs(jobs: list[Job]) -> None:
    st.header("Progress")
    stopped = any(j.state != "done" and j.state != "needs_attention" for j in jobs) and not runner.is_running()
    if stopped:
        if any(j.state in ACTIVE for j in jobs):
            st.info("Processing was interrupted. Choose Process now to pick up where it left off.")
        st.button("Process now", icon=":material/play_arrow:", on_click=runner.start_in_background)
    unfinished = [j for j in reversed(jobs) if j.state != "done"]
    for job in [*unfinished, *[j for j in jobs if j.state == "done"][:10]]:
        show_job(job)


def retry(id: str) -> None:
    ui.get_queue().retry(id)
    runner.start_in_background()


def use_text(id: str) -> None:
    if (text := st.session_state[f"text_{id}"]).strip():
        ui.get_queue().attach_text(id, text)
        runner.start_in_background()


def show_job(job: Job) -> None:
    with st.container(border=True):
        st.markdown(f"**{ui.plain(job.label)}**")
        st.caption(STATES[job.state])
        if job.message:
            st.text(job.message)
        stuck = job.state == "needs_attention"
        can_paste = stuck and job.kind in ADDS_ENTRY
        in_apple_news = can_paste and is_apple_news(job.url) and notes.available()
        if in_apple_news:
            st.markdown("If you can read this article in Apple News, open it there, copy its text and paste it below.")
        if can_paste:
            st.text_area("Paste the text instead", key=f"text_{job.id}", height=100)
        if stuck or job.state == "waiting":
            with st.container(horizontal=True):
                if in_apple_news:
                    st.button(
                        "Open in Apple News",
                        key=f"news_{job.id}",
                        icon=":material/open_in_new:",
                        on_click=notes.open_in_apple_news,
                        args=(job.url,),
                    )
                if can_paste:
                    st.button("Use this text", key=f"use_{job.id}", on_click=use_text, args=(job.id,))
                if stuck:
                    st.button("Retry", key=f"retry_{job.id}", on_click=retry, args=(job.id,))
                st.button("Remove", key=f"remove_{job.id}", on_click=ui.get_queue().remove, args=(job.id,))
        if job.related_documents:
            st.markdown("This page links to standards documents. Add them too?")
            chosen = [u for u in job.related_documents if st.checkbox(ui.plain(u), key=f"{job.id}_{u}")]
            if st.button("Add selected", key=f"related_{job.id}", disabled=not chosen):
                for url in chosen:
                    ui.get_queue().add_link(url)
                runner.start_in_background()
                ui.get_queue().set_related(job.id, [u for u in job.related_documents if u not in chosen])
                st.rerun()
