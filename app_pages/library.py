import hashlib
from datetime import date, timedelta

import streamlit as st

from app_pages import entry as entry_view
from cybernews import ui
from cybernews.export import entries_csv, entries_json
from cybernews.index import Filters
from cybernews.settings import load_settings
from cybernews.store import FolderUnavailable

CHOOSE = "Choose dates"
PERIODS = {"Any time": None, "Past month": 31, "Past 6 months": 183, "Past year": 366, CHOOSE: None}
SORTS = {"Newest added": "added", "Newest published": "published", "Best match": "relevance"}
STATUSES = {
    "Everything": "active",
    "With a passage not found in the source": "passage_missing",
    "With a failed draft": "failed_draft",
    "Same link as another entry": "duplicate",
    "Deleted": "deleted",
}

st.title("Library")
store = ui.open_store(load_settings())
index = ui.get_index()
try:
    problems = index.sync(store)
    topics = {t.id: t.name for t in store.topics() if t.status != "merged"}
except FolderUnavailable as e:
    st.error(ui.plain(str(e)))
    st.stop()
if problems:
    st.warning(f"{len(problems)} file(s) in the shared folder need a look. See Settings.")

facets = index.facets()
text = st.text_input("Search", placeholder="Words in the title, summary or source", icon=":material/search:")
topic_box, kind_box, period_box, sort_box = st.columns(4)
topic_ids = topic_box.multiselect("Topic", list(topics), format_func=topics.get, placeholder="All")
kinds = kind_box.multiselect("Kind", facets["kinds"], format_func=str.capitalize, placeholder="All")
period_name = period_box.selectbox("Dates", list(PERIODS))
period = PERIODS[period_name]
date_from, date_to = date.today() - timedelta(days=period) if period else None, None
sort = SORTS[sort_box.selectbox("Sort", list(SORTS))]
if period_name == CHOOSE:
    limits = {"min_value": date(1970, 1, 1), "max_value": date(2100, 1, 1)}
    from_box, to_box, _ = st.columns([1, 1, 2])
    date_from = from_box.date_input("From", None, **limits)
    date_to = to_box.date_input("To", None, **limits)
with st.expander("More filters"):
    columns = st.columns(3)
    more = {
        name: columns[n % 3].multiselect(label, facets[name], placeholder="All")
        for n, (name, label) in enumerate(
            {
                "sectors": "Sector",
                "attack_types": "Attack type",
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


def listed():
    entries = {e.id: e for e in store.scan().entries}
    return [entries[r.id] for r in rows if r.id in entries]


if error := st.session_state.pop("entry_error", None):
    st.error(ui.plain(error))
if deleted := st.session_state.pop("just_deleted", None):
    with st.container(horizontal=True, vertical_alignment="center"):
        st.markdown(f"Deleted: {ui.plain(deleted.title)}")
        st.button("Undo", on_click=entry_view.set_deleted, args=(store, deleted, False))
if rows:

    def note(row) -> str:
        notes = ["Same link as another entry"] if row.duplicate_of else []
        return "; ".join(notes + (["A draft failed"] if row.has_failed_draft else []))

    table = [
        {
            "Date": r.published_on or r.added_on,
            "Title": r.title,
            "Kind": r.kind.capitalize(),
            "Topics": ", ".join(r.topics),
            "Publisher": r.publisher or "",
            "Note": note(r),
        }
        for r in rows
    ]
    st.caption(f"{len(rows)} found. Tick a row to open it.")
    table_key = "table_" + hashlib.sha256(repr([r.id for r in rows]).encode()).hexdigest()

    def open_row() -> None:
        entry_view.stop_editing()
        ticked = st.session_state[table_key].selection.rows
        if ticked:
            st.query_params["entry"] = rows[ticked[0]].id
        else:
            st.query_params.pop("entry", None)

    st.dataframe(table, hide_index=True, key=table_key, on_select=open_row, selection_mode="single-row")
    with st.container(horizontal=True):
        csv, json = lambda: entries_csv(listed(), store.resolved_topics()), lambda: entries_json(listed(), store.resolved_topics())
        st.download_button("Download CSV", csv, "cybersecurity-news.csv", mime="text/csv", on_click="ignore")
        st.download_button("Download JSON", json, "cybersecurity-news.json", mime="application/json", on_click="ignore")
elif text or filters != Filters():
    st.info("Nothing matches. Try fewer words or filters.")
else:
    st.info("The library is empty. Open the Add page to send it some links.")

if entry_id := st.query_params.get("entry"):
    try:
        entry = store.load(entry_id)
    except KeyError:
        st.warning("That entry is no longer in the collection.")
    else:
        st.divider()
        entry_view.show(entry, store, index)
