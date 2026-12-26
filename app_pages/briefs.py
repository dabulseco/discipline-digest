import hashlib
from datetime import datetime, timezone

import streamlit as st

from app_pages import progress
from cybernews import runner, ui
from cybernews.briefs import Proposal, changed_sources, propose
from cybernews.documents import BRIEF_NOTICE, SECTION_TITLES, SUMMARY_TITLE
from cybernews.models import UNTITLED, Brief, BriefPoint, BriefRequest, KeyFact, new_id
from cybernews.store import FolderUnavailable

COPIES = {
    ".docx": ("Open Word file", ":material/description:"),
    ".html": ("Open web page", ":material/language:"),
}
CHANGES = {"changed": "Source entry has changed", "deleted": "Source entry was deleted", "missing": "Source entry is not on this computer"}

drawn_at = datetime.now(timezone.utc)  # anything added later was not on the screen
settings = ui.current()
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


def pick(proposals: list[Proposal], context: str) -> bool:
    """Tick boxes grouped by event. False if none is ticked."""
    summary = st.container()
    groups: dict[str, list[Proposal]] = {}
    for p in proposals:
        groups.setdefault(p.row.incident_id or p.row.id, []).append(p)
    chosen, events = 0, set()
    with st.container(border=True):
        for key, group in groups.items():
            if len(group) > 1:
                st.markdown(f"**{ui.plain(group[0].row.incident_name or group[0].row.title)}** ({len(group)} reports)")
            for p in group:
                row = p.row
                details = " | ".join(str(x) for x in (row.published_on or row.added_on, row.kind, row.publisher) if x)
                badge = ":orange-badge[new] " if p.is_new else ":gray-badge[not offered before] " if p.is_late else ""
                label = f"{badge}{ui.plain(row.title)} ({ui.plain(details)})"
                if st.checkbox(label, p.ticked, key=f"pick_{context}_{row.id}"):
                    chosen += 1
                    if row.kind != "standard" and (row.kind == "news" or row.incident_id):
                        events.add(key)
    summary.caption(coverage(events, chosen))
    return chosen > 0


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
    any_chosen = pick(proposals, context)
    st.checkbox(
        "Primary model only (faster)",
        key="primary_only",
        help="One model reads the entries, so there is nothing to compare its work with.",
    )
    shown = [p.row.id for p in proposals]
    st.button("Write brief", type="primary", disabled=not any_chosen, on_click=start, args=(shown, context, request | {"asked_at": drawn_at}))


def start(shown: list[str], context: str, request: dict) -> None:
    """Uses the entries that were on the screen, even if others have been added since."""
    state = st.session_state
    chosen = [i for i in shown if state.get(f"pick_{context}_{i}")]
    if not chosen:
        return
    offered = dict.fromkeys([*shown, *request.pop("already_there", [])])
    if typed := state.get("brief_title", "").strip():
        request |= {"title": typed, "own_title": True}
    id = new_id()
    request = {"series_id": id, "own_title": False} | request
    excluded = [i for i in offered if i not in chosen]
    ui.get_queue().add_brief(
        BriefRequest(
            id=id,
            entry_ids=chosen,
            excluded_ids=excluded,
            primary_only=state.primary_only,
            **request,
        )
    )
    runner.start_in_background()
    stop_choosing()
    close()  # the list of briefs shows progress
    st.toast("The brief is being written.")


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
        title = picked["question"] or UNTITLED
        st.text_input("Title (optional)", key="brief_title", placeholder="Leave empty to have one written from the executive summary")
        # What the search would also have found is not new later on.
        found = matches(picked["question"], None, None, None) if picked["question"] else []
        finish(proposals, title=title, question=picked["question"], already_there=[p.row.id for p in found])
        return
    about = st.segmented_control("About", ["A topic", "A question"], default="A topic", required=True)
    subject_box, period_box = st.columns([3, 1])
    question = topic_id = None
    if about == "A question":
        question = subject_box.text_input("What are you writing about?", placeholder=f"something about {store.profile.subject}" if store.profile else "attacks on schools").strip() or None
    else:
        names = {t.id: t.name for t in sorted(topics.values(), key=lambda t: t.name.lower())}
        topic_id = subject_box.selectbox(
            "Topic",
            [i for i in ui.with_chosen(list(names), "brief_topic") if i in topics],
            None,
            format_func=lambda i: topics[i].name,
            placeholder="Choose a topic",
            key="brief_topic",
        )
        topic_id = topics[topic_id].id if topic_id else None  # it may have been merged since it was chosen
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
    kept = brief.model_dump(include={"series_id", "question", "topic_id", "date_from", "date_to"})
    topic = topics.get(brief.topic_id)
    subject = brief.question or (topic.name if topic else UNTITLED)
    own = brief.own_title if brief.own_title is not None else brief.title not in (subject, UNTITLED)
    kept |= {"title": brief.title if own else subject, "own_title": own}
    finish(repeat(brief), version=max(versions) + 1, already_there=brief.excluded_ids, **kept)


# Reading


def cite(number: int, brief: Brief) -> str:
    return rf"[\[{number}\]]({ui.entry_address(brief.sources[number - 1].entry_id)})"


def sentence(point: BriefPoint, brief: Brief) -> str:
    return f"{ui.plain(point.text)} {''.join(cite(n, brief) for n in point.cites)}".strip()


def attempt(action, *args) -> None:
    try:
        action(*args)
    except (OSError, FolderUnavailable) as e:
        st.session_state.copy_error = str(e)


def show_point(point: BriefPoint, brief: Brief) -> None:
    st.markdown(f"- {sentence(point, brief)}")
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
    if brief.question and brief.question != brief.title:
        st.caption(f"Question: {ui.plain(brief.question)}")
    elif (topic := topics.get(brief.topic_id)) and topic.name != brief.title:
        st.caption(f"Topic: {ui.plain(topic.name)}")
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
        copies = store.documents(brief)
        for copy in copies:
            label, icon = COPIES[copy.suffix]
            st.button(label, key=copy.name, icon=icon, on_click=attempt, args=(ui.open_file, copy))
        if len({c.suffix for c in copies}) < len(COPIES):
            st.button("Save as Word and web page", icon=":material/save:", on_click=attempt, args=(store.save_documents, brief))
        proposals = repeat(brief)
        if new := sum(p.is_new for p in proposals):
            st.markdown(f"{new} new matching {'entry' if new == 1 else 'entries'}")
        if late := sum(p.is_late for p in proposals):
            st.markdown(f"{late} older {'entry also matches' if late == 1 else 'entries also match'} now")
    if error := st.session_state.pop("copy_error", None):
        st.error(ui.plain(error))
    if copies:
        st.caption(ui.plain(f"In the briefs folder of the collection: {', '.join(c.name for c in copies)}"))
    st.info(BRIEF_NOTICE, icon=":material/info:")
    if brief.executive_summary:
        st.subheader(SUMMARY_TITLE)
        st.markdown(" ".join(sentence(s, brief) for s in brief.executive_summary))
        for problem in dict.fromkeys(p for s in brief.executive_summary for p in s.problems):
            st.markdown(f":orange[:material/warning: {ui.plain(problem)}]")
    else:
        st.caption("This version has no executive summary. Refresh the brief to get a new version with one.")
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
    if brief.points_left_out:
        st.caption("Some draft points were left out when the drafts were combined, because they did not fit in the model.")
    if brief.shortened:
        numbers = ", ".join(map(str, brief.shortened))
        st.caption(f"Some facts were left out for at least one model, because these sources were too long for it: {numbers}")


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
            stop_choosing()
            st.query_params["brief"] = brief.id
            st.rerun()
