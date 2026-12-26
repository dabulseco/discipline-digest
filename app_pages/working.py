"""A turning icon on every page while the runner, which is a separate program, is working."""

import streamlit as st

from cybernews import runner, ui
from cybernews.jobs import ACTIVE, JobQueue
from cybernews.settings import data_dir, disciplines

DOING = {"reading": "Reading", "summarizing": "Writing drafts", "merging": "Combining the drafts"}


@st.fragment(run_every=3)
def show() -> None:
    if not runner.is_running():
        return
    jobs = [(d, j) for d in disciplines() for j in JobQueue(data_dir(d.key) / "queue.sqlite").all()]
    waiting = sum(j.state == "waiting" for _, j in jobs)
    if found := next(((d, j) for d, j in jobs if j.state in ACTIVE), None):
        discipline, job = found
        label = f"{DOING[job.state]}: {ui.plain(job.label)}"
        if discipline.key != st.session_state.get("discipline"):
            label = f"{ui.plain(discipline.name)}: {label}"
    else:
        label = "Preparing"
    st.status(f"{label} ({waiting} more waiting)" if waiting else label, state="running", type="compact")
