import streamlit as st

from app_pages import versions
from cybernews import ui
from cybernews.models import Topic
from cybernews.settings import load_settings
from cybernews.store import FolderUnavailable, RevisionConflict, TopicNameTaken

st.title("Topics")
st.caption("Models choose from these topics and may suggest new ones. A suggestion works like any other topic until you decide.")
store = ui.open_store(load_settings())
index = ui.get_index()
try:
    index.sync(store)
    everything = store.topics()
    conflicts = store.conflicts(Topic)
except FolderUnavailable as e:
    st.error(ui.plain(str(e)))
    st.stop()
topics = [t for t in everything if t.status != "merged"]
counts = index.topic_counts()
names = {t.id: t.name for t in topics}


def attempt(action, *args, **kwargs) -> None:
    """Make a change, or keep the reason it was refused for the next run of the page."""
    try:
        action(*args, **kwargs)
    except TopicNameTaken as e:
        st.session_state.topic_error = (str(e), kwargs.get("id"), e.existing)
    except (ValueError, KeyError, FolderUnavailable, RevisionConflict) as e:
        st.session_state.topic_error = (str(e), None, None)


def save(topic: Topic) -> None:
    """Only what was changed here, so that someone else's change is not undone."""
    changes = {f: v for f in ("name", "description") if (v := st.session_state[f"{f}_{topic.id}"]) != getattr(topic, f)}
    if changes:
        attempt(store.change_topic, id=topic.id, **changes)


def add() -> None:
    attempt(store.add_topic, st.session_state.new_name, st.session_state.new_description)
    if "topic_error" not in st.session_state:
        st.session_state.new_name = st.session_state.new_description = ""


def show(topic: Topic) -> None:
    with st.container(border=True):
        new = " :orange-badge[new]" if topic.status == "suggested" else ""
        st.markdown(f"**{ui.plain(topic.name)}**{new}")
        st.caption(ui.plain(" | ".join(x for x in (topic.description, ui.entries(counts.get(topic.id, 0))) if x)))
        with st.container(horizontal=True):
            if topic.status == "suggested":
                st.button(
                    "Approve",
                    key=f"approve_{topic.id}",
                    icon=":material/check:",
                    on_click=attempt,
                    args=(store.change_topic, topic.id),
                    kwargs={"approve": True},
                )
            with st.popover("Rename"), st.form(f"rename_{topic.id}", border=False):
                st.text_input("Name", topic.name, key=f"name_{topic.id}")
                st.text_input("Description", topic.description, key=f"description_{topic.id}")
                st.form_submit_button("Save", key=f"save_{topic.id}", on_click=save, args=(topic,))
            with st.popover("Merge"):
                others = [i for i in names if i != topic.id]
                target = st.selectbox(
                    "Merge into", others, None, format_func=names.get, key=f"target_{topic.id}", placeholder="Choose a topic"
                )
                st.button(
                    f"Merge and move {ui.entries(counts.get(topic.id, 0))}",
                    key=f"merge_{topic.id}",
                    type="primary",
                    disabled=target is None,
                    on_click=attempt,
                    args=(store.merge_topic, topic.id, target),
                )


if error := st.session_state.pop("topic_error", None):
    message, id, existing = error
    st.error(ui.plain(message))
    if id:
        st.button(f"Merge into {ui.plain(existing.name)}", on_click=attempt, args=(store.merge_topic, id, existing.id))

versions.show(conflicts, "topic", {t.id: t.name for t in everything}, store, attempt)
if suggested := [t for t in topics if t.status == "suggested"]:
    st.header("Suggested")
    for topic in suggested:
        show(topic)
st.header("Topics in use")
for topic in topics:
    if topic.status == "active":
        show(topic)

st.header("Add a topic")
with st.form("add_topic"):
    st.text_input("Name of the new topic", key="new_name")
    st.text_input("What it covers (optional)", key="new_description")
    st.form_submit_button("Add topic", on_click=add)
