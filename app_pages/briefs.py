import hashlib

import streamlit as st

from app_pages import progress
from cybernews import runner, ui
from cybernews.briefs import Proposal, changed_sources, propose
from cybernews.export import BRIEF_NOTICE, SECTION_TITLES, brief_markdown
from cybernews.models import Brief, BriefPoint, BriefRequest, KeyFact, new_id
from cybernews.settings import load_settings
from cybernews.store import FolderUnavailable

CHANGES = {"changed": "Source entry has changed", "deleted": "Source entry was deleted"}

settings = load_settings()
st.title("Briefs")
store = ui.open_store(settings)
index = ui.get_index()
try:
    index.sync(store)
    topics = store.resolved_topics()
    briefs = store.briefs()
except FolderUnavailable as e:
    st.error(ui.plain(str(e)))
    st.stop()


def coverage(events: set, entries: int) -> str:
    found = f"{len(events)} {'event' if len(events) == 1 else 'events'}"
    return f"{ui.entries(entries)} covering {found}" if events else ui.entries(entries)


# Choosing entries


def pick(proposals: list[Proposal], context: str) -> tuple[list[str], list[str]]:
    """Tick boxes grouped by event. Returns the entries that are ticked, and those that are not."""
    summary = st.container()
    groups: dict[str, list[Proposal]] = {}
    for p in proposals:
        groups.setdefault(p.row.incident_id or p.row.id, []).append(p)
    chosen, rest, events = [], [], set()
    with st.container(border=True):
        for key, group in groups.items():
            if len(group) > 1:
                st.markdown(f"**{ui.plain(group[0].row.incident_name or group[0].row.title)}** ({len(group)} reports)")
            for p in group:
                row = p.row
                details = " | ".join(str(x) for x in (row.published_on or row.added_on, row.kind, row.publisher) if x)
                label = f"{':orange-badge[new] ' if p.is_new else ''}{ui.plain(row.title)} ({ui.plain(details)})"
                if st.checkbox(label, p.ticked, key=f"pick_{context}_{row.id}"):
                    chosen.append(row.id)
                    if row.kind != "standard" and (row.kind == "news" or row.incident_id):
                        events.add(key)
                else:
                    rest.append(row.id)
    summary.caption(coverage(events, len(chosen)))
    return chosen, rest


def matches(question, topic_id, date_from, date_to, previous=None) -> list[Proposal]:
    vector = ui.meaning_of(settings, question or "")
    return propose(index, settings, question, topic_id, date_from, date_to, vector, previous)


def repeat(brief: Brief) -> list[Proposal]:
    """What the search behind a brief finds now."""
    topic = topics.get(brief.topic_id)
    return matches(brief.question, topic.id if topic else None, brief.date_from, brief.date_to, brief)


def finish(proposals: list[Proposal], **request) -> None:
    """The entries to use, and the button that starts the work."""
    if not proposals:
        st.info("No entries match.")
        return
    # Another search starts with fresh ticks. Changing only the title does not.
    search = [request.get(k) for k in ("series_id", "question", "topic_id", "date_from", "date_to")]
    context = hashlib.sha256(repr(search).encode()).hexdigest()[:12]
    chosen, rest = pick(proposals, context)
    primary_only = st.checkbox(
        "Primary model only (faster)", help="One model reads the entries, so there is nothing to compare its work with."
    )
    already = request.pop("already_there", [])
    if st.button("Write brief", type="primary", disabled=not chosen):
        excluded = [*rest, *(i for i in already if i not in chosen and i not in rest)]
        id = new_id()
        request = {"series_id": id} | request
        ui.get_queue().add_brief(
            BriefRequest(id=id, entry_ids=chosen, excluded_ids=excluded, primary_only=primary_only, **request)
        )
        runner.start_in_background()
        stop_choosing()
        st.toast("The brief is being written.")
        st.rerun()


def stop_choosing() -> None:
    for name in ("new_brief", "refreshing"):
        st.session_state.pop(name, None)


def new_brief() -> None:
    st.header("New brief")
    if picked := st.session_state.get("new_brief"):
        st.caption("From the entries listed in the Library.")
        st.button("Start over", on_click=stop_choosing)
        rows = {r.id: r for r in index.search()}
        proposals = [Proposal(rows[i], True) for i in picked["ids"] if i in rows]
        title = st.text_input("Title", picked["question"] or "Selected entries").strip() or "Selected entries"
        # What the search would also have found is not new later on.
        found = matches(picked["question"], None, None, None) if picked["question"] else []
        finish(proposals, title=title, question=picked["question"], already_there=[p.row.id for p in found])
        return
    about = st.segmented_control("About", ["A topic", "A question"], default="A topic", required=True)
    subject_box, period_box = st.columns([3, 1])
    question = topic_id = None
    if about == "A question":
        question = subject_box.text_input("What are you writing about?", placeholder="attacks on schools").strip() or None
    else:
        names = {t.id: t.name for t in sorted(topics.values(), key=lambda t: t.name.lower())}
        topic_id = subject_box.selectbox("Topic", list(names), None, format_func=names.get, placeholder="Choose a topic")
    date_from, date_to = ui.choose_dates(period_box)
    if question or topic_id:
        finish(
            matches(question, topic_id, date_from, date_to),
            title=question or topics[topic_id].name,
            question=question,
            topic_id=topic_id,
            date_from=date_from,
            date_to=date_to,
        )


def refresh(brief: Brief) -> None:
    versions = [b.version for b in briefs if b.series_id == brief.series_id]
    st.header(f"Refresh: {ui.plain(brief.title)}")
    st.caption("The brief is written again from these entries, as a new version. The versions you have stay as they are.")
    st.button("Cancel", on_click=stop_choosing)
    kept = brief.model_dump(include={"series_id", "title", "question", "topic_id", "date_from", "date_to"})
    finish(repeat(brief), version=max(versions) + 1, already_there=brief.excluded_ids, **kept)


# Reading


def cite(number: int, brief: Brief) -> str:
    return rf"[\[{number}\]](/?entry={brief.sources[number - 1].entry_id})"


def show_point(point: BriefPoint, brief: Brief) -> None:
    st.markdown(f"- {ui.plain(point.text)} {''.join(cite(n, brief) for n in point.cites)}")
    for problem in point.problems:
        st.markdown(f":orange[:material/warning: {ui.plain(problem)}]")


def show_fact(fact: KeyFact) -> None:
    st.markdown(f"- {ui.plain(fact.statement)}")
    if fact.passage_found:
        st.caption(f"Source: “{ui.plain(fact.passage)}”{f' (page {fact.page})' if fact.page else ''}")
    else:
        st.caption(":orange[:material/warning: Passage not found in source]")


def start_refresh(brief: Brief) -> None:
    stop_choosing()
    st.session_state.refreshing = brief.id


def close() -> None:
    st.query_params.pop("brief", None)


def show(brief: Brief) -> None:
    st.button("All briefs", icon=":material/arrow_back:", on_click=close)
    st.header(ui.plain(brief.title))
    versions = {b.id: b for b in briefs if b.series_id == brief.series_id}
    st.caption(
        f"{coverage({s.event for s in brief.sources if s.event is not None}, len(brief.sources))}. "
        f"Version {brief.version}, {brief.created_at.astimezone().date()}"
    )
    if len(versions) > 1:
        ids = sorted(versions, key=lambda i: versions[i].version, reverse=True)
        other = st.selectbox(
            "Version",
            ids,
            ids.index(brief.id),
            format_func=lambda i: f"{versions[i].version} ({versions[i].created_at.astimezone().date()})",
            key=f"version_{brief.id}",
        )
        if other != brief.id:
            st.query_params["brief"] = other
            st.rerun()
    with st.container(horizontal=True, vertical_alignment="center"):
        st.button("Refresh", icon=":material/refresh:", on_click=start_refresh, args=(brief,))
        name = f"brief-{brief.id}.md"
        st.download_button("Download", lambda: brief_markdown(brief), name, mime="text/markdown", on_click="ignore")
        if new := sum(p.is_new for p in repeat(brief)):
            st.markdown(f"{new} new matching {'entry' if new == 1 else 'entries'}")
    st.info(BRIEF_NOTICE, icon=":material/info:")
    for name, title in SECTION_TITLES.items():
        if points := brief.sections.get(name):
            st.subheader(title)
            for point in points:
                show_point(point, brief)

    st.subheader("Sources")
    changes = changed_sources(brief, {e.id: e for e in store.scan().entries})
    for source in brief.sources:
        details = " | ".join(str(x) for x in (source.publisher, source.published_on, source.kind) if x)
        st.markdown(f"{cite(source.number, brief)} **{ui.plain(source.title)}** ({ui.plain(details)})")
        if change := changes.get(source.number):
            st.markdown(f":orange[:material/warning: {CHANGES[change]}]")
        with st.expander("What the brief relied on"):
            st.markdown(ui.plain(source.overview))
            for fact in source.facts:
                show_fact(fact)

    models = f"Drafts by {', '.join(brief.draft_models)}"
    if not brief.primary_only:
        models += f"; combined by {brief.primary_model}"
    if brief.failed_models:
        models += f"; did not finish: {', '.join(brief.failed_models)}"
    st.caption(ui.plain(models))
    if brief.read_in_groups:
        st.caption("There were too many entries to read at once, so they were read in groups and then combined.")


opened = next((b for b in briefs if b.id == st.query_params.get("brief")), None)
refreshing = next((b for b in briefs if b.id == st.session_state.get("refreshing")), None)
if refreshing:
    refresh(refreshing)
elif opened and "new_brief" not in st.session_state:
    show(opened)
else:
    new_brief()
    progress.show(lambda job: job.kind == "brief" and job.state != "done")
    latest: dict[str, Brief] = {}
    for brief in briefs:
        if brief.series_id not in latest or brief.version > latest[brief.series_id].version:
            latest[brief.series_id] = brief
    if latest:
        st.header("Saved briefs")
    for brief in latest.values():
        label = f"{ui.plain(brief.title)} (version {brief.version}, {brief.created_at.astimezone().date()})"
        if st.button(label, key=f"open_{brief.id}", type="tertiary"):
            st.query_params["brief"] = brief.id
            st.rerun()
