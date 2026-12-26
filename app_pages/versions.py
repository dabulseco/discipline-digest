"""Choosing between two versions of a topic or event. Shown by the Topics and Library pages."""

from collections.abc import Callable

import streamlit as st

from cybernews import ui
from cybernews.models import Incident, Topic
from cybernews.store import Store


def show(conflicts: list[tuple], what: str, names: dict[str, str], store: Store, attempt: Callable) -> None:
    for number, (current, other) in enumerate(conflicts):
        with st.container(border=True):
            st.warning(f"This {what} was changed on two computers at the same time. Choose which version to keep.")
            for column, label, record in zip(st.columns(2), ("This version", "The other"), (current, other)):
                column.caption(label)
                column.markdown(f"**{ui.plain(record.name)}**")
                if description := getattr(record, "description", ""):
                    column.markdown(ui.plain(description))
                column.markdown(status(record, names))
            with st.container(horizontal=True):
                for label, keep, drop in (
                    ("Keep this version", current, other),
                    ("Use the other version", other, current),
                ):
                    key = f"{label}_{what}_{current.id}_{number}"
                    st.button(label, key=key, on_click=attempt, args=(store.settle, keep, drop))


def status(record: Topic | Incident, names: dict[str, str]) -> str:
    if record.status == "merged":
        return f"Merged into {ui.plain(names.get(record.merged_into, 'another one'))}"
    return "Suggested" if record.status == "suggested" else "In use"
