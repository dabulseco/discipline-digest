import hashlib
import re
from collections import Counter

import streamlit as st

from app_pages import entry as entry_view
from cybernews import runner, ui
from cybernews.export import entries_csv, entries_json
from cybernews.index import Filters, Row
from cybernews.store import FolderUnavailable

SORTS = {"Newest added": "added", "Newest published": "published", "Best match": "relevance"}
STATUSES = {
    "Everything": "active",
    "With a passage not found in the source": "passage_missing",
    "With a failed draft": "failed_draft",
    "Same link as another entry": "duplicate",
    "Deleted": "deleted",
}

st.title("Library")
settings = ui.current()
store = ui.open_store(settings)
index = ui.get_index()
try:
    problems = index.sync(store)
    topics = store.resolved_topics()
except FolderUnavailable as e:
    st.error(ui.plain(str(e)))
    st.stop()
if problems:
    st.warning(f"{len(problems)} file(s) in the shared folder need a look. See Settings.")

facets = index.facets()
text = st.text_input("Search", placeholder="Words in the title, summary or source", icon=":material/search:")
topic_box, kind_box, period_box, sort_box = st.columns(4)
current = list(dict.fromkeys(t.id for t in sorted(topics.values(), key=lambda t: t.name.lower())))
topic_ids = topic_box.multiselect(
    "Topic",
    [i for i in ui.with_chosen(current, "topics") if i in topics],
    format_func=lambda i: topics[i].name,
    placeholder="All",
    key="topics",
)
topic_ids = [topics[i].id for i in topic_ids]  # a topic may have been merged since it was chosen
kinds = kind_box.multiselect(
    "Kind", ui.with_chosen(facets["kinds"], "kinds"), format_func=str.capitalize, placeholder="All", key="kinds"
)
sort = SORTS[sort_box.selectbox("Sort", list(SORTS))]
date_from, date_to = ui.choose_dates(period_box)
with st.expander("More filters"):
    columns = st.columns(3)
    more = {
        name: columns[n % 3].multiselect(label, ui.with_chosen(facets[name], name), placeholder="All", key=name)
        for n, (name, label) in enumerate(
            {
                "sectors": "Sector",
                "attack_types": ui.category(store.profile),
                "organizations": "Organization",
                "publishers": "Publisher",
                "audience": "Audience",
                "grade_levels": "Grade level",
            }.items()
        )
    }
    status = STATUSES[st.selectbox("Show", list(STATUSES))]

filters = Filters(topic_ids=topic_ids, kinds=kinds, date_from=date_from, date_to=date_to, status=status, **more)
rows = index.search(text, filters, sort)
vector = ui.meaning_of(settings, text)
found = {r.id for r in rows}
related = []
if vector:
    closest = index.related(vector, settings.embedding_model, filters, limit=len(found) + 10)
    related = [r for r in closest if r.id not in found][:10]


def listed():
    entries = {e.id: e for e in store.scan().entries}
    return [entries[r.id] for r in rows if r.id in entries]


if error := st.session_state.pop("entry_error", None):
    st.error(ui.plain(error))
if deleted := st.session_state.pop("just_deleted", None):
    with st.container(horizontal=True, vertical_alignment="center"):
        st.markdown(f"Deleted: {ui.plain(deleted.title)}")
        st.button("Undo", on_click=entry_view.set_deleted, args=(store, deleted, False))


def choose_for_brief(shown: dict) -> None:
    st.session_state.new_brief = shown


def by_event(rows: list[Row]) -> list[Row]:
    """One row for each event, showing the newest of its reports."""
    first: dict[str, Row] = {}
    for row in rows:
        first.setdefault(row.incident_id or row.id, row)
    return [r.model_copy(update={"title": r.incident_name or r.title}) for r in first.values()]


def show_table(rows: list[Row], sources: Counter | None = None) -> None:
    def note(row: Row) -> str:
        notes = ["Same link as another entry"] if row.duplicate_of else []
        return "; ".join(notes + (["A draft failed"] if row.has_failed_draft else []))

    table = [
        {
            "Date": r.published_on or r.added_on,
            "Title": r.title,
            "Kind": r.kind.capitalize(),
            "Topics": ", ".join(r.topics),
            **({"Sources": sources[r.incident_id] or 1} if sources is not None else {"Publisher": r.publisher or ""}),
            "Note": note(r),
        }
        for r in rows
    ]
    key = "table_" + hashlib.sha256(repr([r.id for r in rows]).encode()).hexdigest()

    def open_row() -> None:
        entry_view.stop_editing()
        ticked = st.session_state[key].selection.rows
        if ticked:
            st.query_params["entry"] = rows[ticked[0]].id
        else:
            st.query_params.pop("entry", None)

    st.dataframe(table, hide_index=True, key=key, on_select=open_row, selection_mode="single-row")


if rows:
    st.caption(f"{len(rows)} found. Tick a row to open it.")
    if st.toggle("Group by event", help="Shows several reports of one event as one row."):
        sources = Counter(r.incident_id for r in index.search() if r.incident_id)
        show_table(by_event(rows), sources)
        if st.button("Check older entries for shared events"):
            ui.get_queue().add_group()
            runner.start_in_background()
            st.toast("Checking. The Add page shows progress.")
    else:
        show_table(rows)
    with st.container(horizontal=True):
        # The entries are passed on as they were listed, even if others have been added since.
        shown = {"ids": [r.id for r in rows], "question": text.strip() or None}
        if status != "deleted" and st.button(
            "Create brief from these", icon=":material/article:", on_click=choose_for_brief, args=(shown,)
        ):
            st.switch_page("app_pages/briefs.py")
        file_name = f"{re.sub(r'[^\w-]+', '-', settings.name).strip('-').lower() or 'collection'}-news"
        topic_files = store.resolved_topics()
        csv, json = lambda: entries_csv(listed(), topic_files, ui.category(store.profile, plural=True)), lambda: entries_json(listed(), topic_files)
        st.download_button("Download CSV", csv, f"{file_name}.csv", mime="text/csv", on_click="ignore")
        st.download_button("Download JSON", json, f"{file_name}.json", mime="application/json", on_click="ignore")
elif text and related:
    st.info("Nothing has all of these words.")
elif text or filters != Filters():
    st.info("Nothing matches. Try fewer words or filters.")
else:
    st.info("The library is empty. Open the Add page to send it some links.")
if related:
    st.subheader("Related by meaning")
    st.caption("The closest entries first. Those further down may have little to do with your search.")
    show_table(related)
if settings.embedding_model:
    if text and vector is None:
        st.caption("Only words were searched, because the embedding model is not available right now.")
    if waiting := len(index.missing_vectors(settings.embedding_model)):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.caption(f"{ui.entries(waiting)} cannot be found by meaning yet.")
            st.button("Prepare now", on_click=runner.start_in_background)

if entry_id := st.query_params.get("entry"):
    try:
        entry = store.load(entry_id)
    except KeyError:
        st.warning("That entry is no longer in the collection.")
    else:
        st.divider()
        entry_view.show(entry, store, index)
