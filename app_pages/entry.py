"""One entry: everything behind its summary, and the controls to correct it. Shown by the Library page."""

from datetime import date

import streamlit as st

from app_pages import versions
from cybernews import runner, ui
from cybernews.edits import apply_edits, differences, get
from cybernews.export import topic_names
from cybernews.incidents import dismiss, join, split
from cybernews.index import Index, Row
from cybernews.models import KINDS, Entry, Extraction, Incident, KeyFact, Summary
from cybernews.store import FolderUnavailable, NewerFormat, RevisionConflict, Store

LISTS = {
    "organizations": "Organizations",
    "sectors": "Sectors",
    "attack_types": "Attack types",
    "audience": "Audience",
    "grade_levels": "Grade levels",
    "skills": "Skills",
    "tags": "Tags",
}


def field_name(field: str) -> str:
    return {"topic_ids": "topics", "user_notes": "notes"}.get(field, field.removeprefix("summary.").replace("_", " "))


def show_list(title: str, items: list[str]) -> None:
    if items:
        st.markdown(f"**{title}**\n" + "\n".join(f"- {ui.plain(i)}" for i in items))


def show_passage(fact: KeyFact) -> None:
    if fact.passage_found:
        page = f" (page {fact.page})" if fact.page else ""
        st.caption(f"Source: “{ui.plain(fact.passage)}”{page}")
    else:
        st.caption(f"Model’s wording: “{ui.plain(fact.passage)}”")
        st.markdown(":orange[:material/warning: Passage not found in source]")


def show_summary(summary: Summary) -> None:
    st.markdown(ui.plain(summary.overview))
    if summary.key_facts:
        st.markdown("**Key facts**")
    for fact in summary.key_facts:
        with st.container(border=True):
            st.markdown(ui.plain(fact.statement))
            show_passage(fact)
    show_list("Lessons", summary.lessons)


def labels(store: Store) -> dict[str, str]:
    return LISTS | {"attack_types": ui.category(store.profile, plural=True)}


def show_labels(item: Entry | Extraction, store: Store) -> None:
    for field, name in labels(store).items():
        if values := getattr(item, field):
            st.caption(f"**{name}:** {ui.plain(', '.join(values))}")


def show(entry: Entry, store: Store, index: Index) -> None:
    editing: Entry | None = st.session_state.get("editing")
    if editing and editing.id == entry.id:
        if "my_changes" in st.session_state:
            show_conflict(entry, store)
        else:
            show_form(editing, store, index)
        return
    show_other_versions(entry, store)
    show_details(entry, store)
    if not entry.deleted:
        show_event(entry, store, index)


def show_details(entry: Entry, store: Store) -> None:
    st.header(ui.plain(entry.title))
    topics = ", ".join(topic_names(entry, store.resolved_topics()))
    published = f"Published {entry.published_on}" if entry.published_on else "Publication date unknown"
    details = [entry.publisher, published, entry.kind.capitalize(), topics]
    st.caption(ui.plain(" | ".join(d for d in details if d)))
    with st.container(horizontal=True):
        if entry.url and entry.url.lower().startswith(("http://", "https://")):
            st.link_button("Open source", entry.url, icon=":material/open_in_new:")
        if entry.deleted:
            st.button("Restore", icon=":material/undo:", on_click=set_deleted, args=(store, entry, False))
        else:
            st.button("Edit", icon=":material/edit:", on_click=start_editing, args=(entry,))
            with st.popover("Read again", icon=":material/refresh:"):
                st.markdown("The models chosen in Settings will write this entry again. Anything you edited stays as it is.")
                if entry.url:
                    st.button("Download the page again", on_click=read_again, args=(entry, True))
                st.button("Use the saved text", on_click=read_again, args=(entry, False))
            st.button("Delete", icon=":material/delete:", on_click=set_deleted, args=(store, entry, True))
    if entry.deleted:
        st.warning("This entry is deleted.")
    st.caption(f":material/info: {ui.AI_NOTICE}")
    if entry.edited_fields:
        st.caption(f"Edited by hand: {', '.join(field_name(f) for f in entry.edited_fields)}")

    if entry.user_notes:
        st.markdown("**Your notes**")
        st.text(entry.user_notes)
    show_summary(entry.summary)
    show_list("Where the drafts disagreed", entry.summary.disagreements)
    show_labels(entry, store)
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
                    show_labels(draft.output, store)
                else:
                    st.warning(ui.plain(draft.error or "This draft failed."))


def show_event(entry: Entry, store: Store, index: Index) -> None:
    rows = {r.id: r for r in index.search() if r.id != entry.id}
    own = {entry.incident_id, getattr(store.resolved_incidents().get(entry.incident_id), "id", None)} - {None}
    same = [r for r in rows.values() if r.incident_id in own]
    # A suggestion is stored with one of the two entries, but shown on both.
    maybe = [r for r in rows.values() if r not in same and (r.id in entry.incident_suggestions or entry.id in r.suggestions)]
    st.subheader("Reports of the same event")
    conflicts = [c for c in store.conflicts(Incident) if c[0].id in own]
    versions.show(conflicts, "event", {i.id: i.name for i in store.incidents()}, store, attempt)
    for row in same:
        st.button(describe(row), key=f"open_{row.id}", type="tertiary", on_click=open_entry, args=(row.id,))
    with st.container(horizontal=True):
        if entry.incident_id:
            st.button("Not part of this event", on_click=attempt, args=(split, store, entry.id))
        with st.popover("Add a report"):
            others = [i for i in rows if rows[i] not in same]
            chosen = st.selectbox(
                "Report of the same event",
                others,
                None,
                format_func=lambda i: describe(rows[i]),
                placeholder="Choose an entry",
                key=f"join_{entry.id}",
            )
            st.button("Join", disabled=chosen is None, on_click=attempt, args=(join, store, entry.id, chosen))
    for row in maybe:
        with st.container(border=True):
            st.markdown("This may be about the same event:")
            st.button(describe(row), key=f"open_{row.id}", type="tertiary", on_click=open_entry, args=(row.id,))
            with st.container(horizontal=True):
                pair = (store, entry.id, row.id)
                st.button("Same event", key=f"same_{row.id}", on_click=attempt, args=(join, *pair))
                st.button("Different event", key=f"different_{row.id}", on_click=attempt, args=(dismiss, *pair))


def describe(row: Row) -> str:
    details = " | ".join(str(x) for x in (row.publisher, row.published_on) if x)
    return ui.plain(f"{row.title} ({details})" if details else row.title)


def open_entry(id: str) -> None:
    st.query_params["entry"] = id


def attempt(action, *args) -> None:
    try:
        action(*args)
    except (FolderUnavailable, NewerFormat, RevisionConflict, KeyError) as e:
        st.session_state.entry_error = str(e)


def read_again(entry: Entry, download: bool) -> None:
    ui.get_queue().add_reread(entry, download)
    runner.start_in_background()
    st.toast("Reading it again. The Add page shows progress.")


# Editing


def start_editing(entry: Entry) -> None:
    stop_editing()
    st.session_state.editing = entry


def stop_editing() -> None:
    for name in ("editing", "choices", "my_changes", "compared"):
        st.session_state.pop(name, None)


def show_form(entry: Entry, store: Store, index: Index) -> None:
    """Edits the entry as it was when editing began, so that a change made elsewhere is noticed on saving."""
    st.header("Edit entry")
    if "choices" not in st.session_state:
        # Fixed until editing ends: Streamlit forgets what was chosen if a list of options changes.
        resolved = store.resolved_topics()
        names = {t.id: t.name for t in resolved.values()}
        chosen = list(dict.fromkeys(resolved[t].id for t in entry.topic_ids if t in resolved))
        st.session_state.choices = names, chosen, index.facets()
    names, current_topics, known = st.session_state.choices
    with st.form(f"edit_{entry.id}"):
        values = {"title": st.text_input("Title", entry.title).strip()}
        columns = st.columns(3)
        values["kind"] = columns[0].selectbox("Kind", KINDS, KINDS.index(entry.kind), format_func=str.capitalize)
        values["publisher"] = columns[1].text_input("Publisher", entry.publisher or "").strip() or None
        values["published_on"] = columns[2].date_input(
            "Published",
            entry.published_on,
            min_value=min(date(1970, 1, 1), entry.published_on or date.max),
            max_value=max(date(2100, 1, 1), entry.published_on or date.min),
        )
        topics = st.multiselect("Topics", list(names), current_topics, format_func=names.get)
        # Left alone unless changed: the entry may refer to a topic by an older id.
        values["topic_ids"] = entry.topic_ids if topics == current_topics else topics
        values["summary.overview"] = st.text_area("Overview", entry.summary.overview, height=160).strip()

        st.markdown("**Key facts**")
        st.caption("Clear a fact to remove it. Passages are quotations, so they cannot be changed.")
        facts = []
        for number, fact in enumerate(entry.summary.key_facts, 1):
            statement = st.text_area(f"Fact {number}", fact.statement, height=68)
            show_passage(fact)
            if statement.strip():
                facts.append(fact.model_copy(update={"statement": statement.strip()}))
        values["summary.key_facts"] = facts
        lessons = st.text_area("Lessons, one per line", "\n".join(entry.summary.lessons))
        values["summary.lessons"] = [x.strip() for x in lessons.splitlines() if x.strip()]

        st.caption("Type to add something that is not in a list.")
        columns = st.columns(2)
        for number, (field, label) in enumerate(labels(store).items()):
            chosen = getattr(entry, field)
            options = list(dict.fromkeys([*chosen, *known.get(field, [])]))
            values[field] = columns[number % 2].multiselect(label, options, chosen, accept_new_options=True)
        values["user_notes"] = st.text_area("Your notes", entry.user_notes)
        with st.container(horizontal=True):
            save = st.form_submit_button("Save", type="primary")
            cancel = st.form_submit_button("Cancel")
    if cancel:
        stop_editing()
        st.rerun()
    if save:
        if not values["title"]:
            st.error("The entry needs a title.")
            return
        changes = {f: v for f, v in values.items() if v != get(entry, f)}
        if changes and not save_changes(entry, changes, store):
            st.session_state.my_changes = changes
        else:
            stop_editing()
        st.rerun()


def save_changes(entry: Entry, changes: dict, store: Store) -> bool:
    """False if the entry was changed somewhere else in the meantime."""
    try:
        store.update(apply_edits(entry, changes))
    except RevisionConflict:
        return False
    except (FolderUnavailable, NewerFormat) as e:
        st.error(ui.plain(str(e)))
        st.stop()
    return True


def compare(one: Entry, other: Entry, labels: tuple[str, str], store: Store) -> None:
    for field, *values in differences(one, other):
        with st.container(border=True):
            st.markdown(f"**{field_name(field).capitalize()}**")
            for column, label, value in zip(st.columns(2), labels, values):
                column.caption(label)
                column.text(readable(field, value, store))


def show_other_versions(entry: Entry, store: Store) -> None:
    for number, other in enumerate(store.other_versions(entry)):
        if not differences(entry, other) and entry.deleted == other.deleted:
            continue  # they differ only in what the app itself keeps track of
        with st.container(border=True):
            st.warning("This entry was saved on two computers at the same time. Choose which version to keep.")
            compare(entry, other, ("This version", "The other"), store)
            if entry.deleted != other.deleted:
                st.markdown(f"{'This' if entry.deleted else 'The other'} version is deleted.")
            with st.container(horizontal=True):
                for label, keep, drop in (("Keep this version", entry, other), ("Use the other version", other, entry)):
                    st.button(label, key=f"{label}_{number}", on_click=attempt, args=(store.settle, keep, drop))


def show_conflict(theirs: Entry, store: Store) -> None:
    changes = st.session_state.my_changes
    mine = apply_edits(theirs, changes)
    st.header("This entry was changed somewhere else")
    st.markdown("Your changes are not saved yet. Compare the two versions of what you changed:")
    compare(mine, theirs, ("Yours", "The other"), store)
    if theirs.deleted:
        st.warning("The other person deleted this entry. Saving your version brings it back.")
    # A version that was never on the screen must not be replaced.
    version = (theirs.revision, theirs.updated_at)
    seen = st.session_state.get("compared", version) == version
    st.session_state.compared = version
    st.caption("Saving yours changes only these fields. Everything else keeps the other version.")
    with st.container(horizontal=True):
        if st.button("Save my version", type="primary"):
            if not seen:
                st.warning("It was changed again just now. Compare once more before saving.")
            else:
                if save_changes(theirs.model_copy(update={"deleted": False}), changes, store):
                    stop_editing()
                st.rerun()
        st.button("Keep the other version", on_click=stop_editing)


def readable(field: str, value, store: Store) -> str:
    if field == "topic_ids":
        names = store.resolved_topics()
        value = [names[t].name for t in value if t in names]
    if isinstance(value, list):
        return "\n".join(v.statement if isinstance(v, KeyFact) else v for v in value) or "(empty)"
    return str(value or "(empty)")


def set_deleted(store: Store, entry: Entry, deleted: bool) -> None:
    try:
        store.set_deleted(entry.id, deleted)
    except (FolderUnavailable, NewerFormat, RevisionConflict) as e:
        st.session_state.entry_error = str(e)
        return
    st.session_state.just_deleted = entry if deleted else None
