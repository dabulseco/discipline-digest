from datetime import date, timedelta

import streamlit as st

from cybernews import ui
from cybernews.index import Filters
from cybernews.models import Entry, Extraction, Summary
from cybernews.settings import load_settings
from cybernews.store import FolderUnavailable, Store

PERIODS = {"Any time": None, "Past month": 31, "Past 6 months": 183, "Past year": 366}
SORTS = {"Newest added": "added", "Newest published": "published", "Best match": "relevance"}


def show_list(title: str, items: list[str]) -> None:
    if items:
        st.markdown(f"**{title}**\n" + "\n".join(f"- {ui.plain(i)}" for i in items))


def show_summary(summary: Summary) -> None:
    st.markdown(ui.plain(summary.overview))
    if summary.key_facts:
        st.markdown("**Key facts**")
    for fact in summary.key_facts:
        with st.container(border=True):
            st.markdown(ui.plain(fact.statement))
            if fact.passage_found:
                page = f" (page {fact.page})" if fact.page else ""
                st.caption(f"Source: “{ui.plain(fact.passage)}”{page}")
            else:
                st.caption(f"Model’s wording: “{ui.plain(fact.passage)}”")
                st.markdown(":orange[:material/warning: Passage not found in source]")
    show_list("Lessons", summary.lessons)


def show_labels(item: Entry | Extraction) -> None:
    labels = {
        "Organizations": item.organizations,
        "Sectors": item.sectors,
        "Attack types": item.attack_types,
        "Audience": item.audience,
        "Grade levels": item.grade_levels,
        "Skills": item.skills,
        "Tags": item.tags,
    }
    for name, values in labels.items():
        if values:
            st.caption(f"**{name}:** {ui.plain(', '.join(values))}")


def show_entry(entry: Entry, store: Store) -> None:
    st.header(ui.plain(entry.title))
    names = store.resolved_topics()
    topics = ", ".join(dict.fromkeys(names[t].name for t in entry.topic_ids if t in names))
    published = f"Published {entry.published_on}" if entry.published_on else "Publication date unknown"
    details = [entry.publisher, published, entry.kind.capitalize(), topics]
    st.caption(ui.plain(" | ".join(d for d in details if d)))
    if entry.url and entry.url.lower().startswith(("http://", "https://")):
        st.link_button("Open source", entry.url, icon=":material/open_in_new:")
    st.caption(f":material/info: {ui.AI_NOTICE}")

    show_summary(entry.summary)
    show_list("Where the drafts disagreed", entry.summary.disagreements)
    show_labels(entry)
    with st.expander("Source text"):
        try:
            st.text(store.source_text(entry.id))
        except (OSError, FolderUnavailable):
            st.info("The source text is not on this computer yet. It may still be syncing.")
    with st.expander(f"Drafts ({len(entry.drafts)}), combined by {ui.plain(entry.primary_model)}"):
        for column, draft in zip(st.columns(max(len(entry.drafts), 1)), entry.drafts):
            with column:
                st.markdown(f"**{ui.plain(draft.model)}**{' (cloud)' if draft.is_cloud else ''}")
                if draft.output:
                    show_summary(draft.output.summary)
                    show_labels(draft.output)
                else:
                    st.warning(ui.plain(draft.error or "This draft failed."))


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
period = PERIODS[period_box.selectbox("Dates", list(PERIODS))]
sort = SORTS[sort_box.selectbox("Sort", list(SORTS))]
with st.expander("More filters"):
    sectors = st.multiselect("Sector", facets["sectors"], placeholder="All")
    attack_types = st.multiselect("Attack type", facets["attack_types"], placeholder="All")

filters = Filters(
    topic_ids=topic_ids,
    kinds=kinds,
    date_from=date.today() - timedelta(days=period) if period else None,
    sectors=sectors,
    attack_types=attack_types,
)
rows = index.search(text, filters, sort)
entry_id = st.query_params.get("entry")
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
    picked = st.dataframe(table, hide_index=True, on_select="rerun", selection_mode="single-row")
    if picked.selection.rows and picked.selection.rows[0] < len(rows):
        entry_id = rows[picked.selection.rows[0]].id
elif text or filters != Filters():
    st.info("Nothing matches. Try fewer words or filters.")
else:
    st.info("The library is empty. Open the Add page to send it some links.")

if entry_id:
    try:
        entry = store.load(entry_id)
    except KeyError:
        st.warning("That entry is no longer in the collection.")
    else:
        st.divider()
        show_entry(entry, store)
