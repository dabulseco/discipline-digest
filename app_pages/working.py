"""A turning icon on every page while the runner, which is a separate program, is working."""

import streamlit as st

from cybernews import runner, ui
from cybernews.jobs import ACTIVE

DOING = {"reading": "Reading", "summarizing": "Writing drafts", "merging": "Combining the drafts"}


@st.fragment(run_every=3)
def show() -> None:
    if not runner.is_running():
        return
    jobs = ui.get_queue().all()
    waiting = sum(j.state == "waiting" for j in jobs)
    if job := next((j for j in jobs if j.state in ACTIVE), None):
        label = f"{DOING[job.state]}: {ui.plain(job.label)}"
    else:
        label = "Preparing"
    st.status(f"{label} ({waiting} more waiting)" if waiting else label, state="running", type="compact")
