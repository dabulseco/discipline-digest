# Plan 2: Organizing and Briefs Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the owner correct and organize the collection, search it by meaning, see reports of one event together, and create cited briefs that combine many entries.

**Architecture:** New logic goes in the `cybernews` package, with thin Streamlit pages over it, as in plan 1. Slow model work (read again, event matching, briefs) runs in the existing background runner as new kinds of job. Briefs and incidents are JSON files in the shared folder; embeddings live only in the disposable local index.

**Tech Stack:** As plan 1, plus numpy 2.5.5 (already installed as part of Streamlit)

**Spec:** `docs/superpowers/specs/2026-12-25-cyber-news-knowledge-base-design.md`

## Where this fits

Plan 1 is complete and on `main`. This plan covers editing, delete and undo, remaining filters, exports, topic management, read again, search by meaning, incidents and briefs. Plan 3 covers web search, feeds, schedules, the OS background worker, the bookmark button, the README and checks on all three systems.

## Proposals to review

The spec leaves these open. Each is the designer's call and can be changed before work starts.

1. **Similarity never groups reports by itself.** Tested on 2026-12-26 with three embedding models: reports of two *different* attacks scored as more alike (0.77 to 0.90) than two reports of the *same* attack (0.72 to 0.87). Similarity only picks candidates; the primary model decides, and "unsure" becomes a suggestion for the user.
2. **Only `news` entries are grouped automatically.** Reports, guidance and standards can be joined by hand.
3. **Search by meaning is shown as its own "Related by meaning" list**, below the word matches, because its scores have no reliable cut-off.
4. **Two extra checks on briefs, done in code.** A point is flagged if it cites nothing or a source that was not selected, or if it contains a number that does not appear in the sources it cites.
5. **The "gaps in the collection" section needs no citations**, since it describes what is missing.
6. **Briefs go ahead of waiting links** in the queue, because someone is waiting for them.
7. **An entry's supporting passages cannot be edited**, only its statements. A passage must stay a quotation.
8. **An uploaded PDF is read again from its saved text**, because the original file is not kept.

## Global Constraints

All of plan 1's Global Constraints still apply. In addition:

- New `Entry` fields have defaults, so entries made by plan 1 open unchanged. `FORMAT_VERSION` stays 1.
- Nothing in the shared folder is ever physically deleted by the app.
- Every page works without an embedding model.
- A model name, similarity score or date alone never decides that two reports are the same event.
- Show on every brief: `Briefs are written by AI and can be wrong. Check each point against its sources before you use it.`
- Automated tests need neither network nor Ollama.

## Review Focus

1. Two people edit one entry at the same time: neither change is lost silently; both versions are shown. Tasks 1 and 3.
2. An entry's incident or topic changes after a brief was written: the brief must *not* say its source changed. It must say so when the cited facts, title or link change, or the entry is deleted. Task 8.
3. A brief's selection is too large for a model: every selected entry is read, original citation numbers survive, and the user is told. Task 8.
4. Read again fails, or its models fail: the existing entry stays exactly as it was. Task 5.
5. The embedding model is changed, removed or stopped: vectors from different models are never compared, and word search still works. Task 6.

## File Structure

```text
cybernews/
  models.py      + Incident, Brief, BriefSource, BriefPoint, BriefRequest; new Entry fields
  store.py       + incidents, briefs, delete/restore, topic editing
  edits.py       new: apply a user's changes, compare versions
  export.py      new: CSV and JSON of entries, Markdown of briefs
  index.py       + deleted entries, more filters, vectors, related()
  llm.py         + embed(), embedding_models()
  incidents.py   new: find candidates, ask the primary model, join and split
  briefs.py      new: propose entries, write, check, compare with current entries
  pipeline.py    share its size-limiting helpers with briefs.py
  prompts.py     + incident and brief instructions
  jobs.py        + job kinds: reread_page, reread_text, group, brief
  runner.py      + handles those kinds; fills in missing vectors
app_pages/
  library.py     list, filters, exports, event view
  entry.py       new: one entry, moved out of library.py as functions, plus editing
  topics.py  briefs.py   new
```

`app_pages/entry.py` is a module imported by `library.py`, not a page in the navigation.

---

### Task 1: Editing, deleting and topic changes in storage

**Files:**
- Create: `cybernews/edits.py`
- Modify: `cybernews/models.py`, `cybernews/store.py`
- Test: `tests/test_edits.py`, `tests/test_store.py`, `tests/test_models.py`

**Interfaces:**
- Produces, in `models.py`: `Entry.incident_suggestions: list[str]` and `Entry.not_same_event: list[str]` (entry ids, default empty). A `created_at` or `updated_at` without a time zone is read as UTC.
- Produces, in `edits.py`:
  - `EDITABLE: tuple[str, ...]` = title, kind, publisher, published_on, topic_ids, tags, organizations, sectors, attack_types, audience, grade_levels, skills, summary.overview, summary.key_facts, summary.lessons, user_notes
  - `apply_edits(entry: Entry, changes: dict[str, Any]) -> Entry`
  - `differences(mine: Entry, theirs: Entry) -> list[tuple[str, Any, Any]]` (field, mine, theirs)
- Produces, in `store.py`: `Store.set_deleted(id: str, deleted: bool) -> Entry`, `Store.add_topic(name, description="") -> Topic`, `Store.change_topic(id, *, name=None, description=None, approve=False) -> Topic`, `Store.merge_topic(id, into: str) -> None`, `TopicNameTaken(existing: Topic)`

- [ ] **Step 1: Write failing tests**

```python
def test_only_real_changes_are_marked_as_edited(sample_entry):
    edited = apply_edits(sample_entry, {"title": "Better title", "kind": sample_entry.kind, "summary.lessons": ["New"]})
    assert edited.title == "Better title" and edited.summary.lessons == ["New"]
    assert edited.edited_fields == ["title", "summary.lessons"]
    assert sample_entry.title != "Better title"  # the original is untouched

def test_notes_are_not_marked_as_edited(sample_entry):
    assert apply_edits(sample_entry, {"user_notes": "Use in unit 3"}).edited_fields == []

def test_other_fields_cannot_be_edited(sample_entry):
    with pytest.raises(ValueError):
        apply_edits(sample_entry, {"drafts": []})

def test_delete_can_be_undone(store, sample_entry):
    store.save_new(sample_entry, "text")
    assert store.set_deleted(sample_entry.id, True).deleted
    assert store.source_text(sample_entry.id) == "text"
    assert not store.set_deleted(sample_entry.id, False).deleted

def test_topic_cannot_take_a_name_in_use(store):
    topic = store.add_topic("Botnets")
    with pytest.raises(TopicNameTaken):
        store.change_topic(topic.id, name="ransomware")

def test_topic_cannot_be_merged_into_itself_or_back(store):
    a, b = store.add_topic("A"), store.add_topic("B")
    store.merge_topic(a.id, b.id)
    assert store.resolve_topic(a.id).id == b.id
    for source, target in ((b.id, a.id), (b.id, b.id)):
        with pytest.raises(ValueError):
            store.merge_topic(source, target)
```

Also test: `differences` lists only editable fields that differ; approving a suggested topic makes it `active` with a higher revision; an entry with `"created_at": "2026-12-25T12:00:00"` loads as UTC.

- [ ] **Step 2:** Run `conda run -n cybernews pytest -q tests/test_edits.py tests/test_store.py tests/test_models.py`. Expected: import failures.
- [ ] **Step 3: Implement.** `merge_topic` refuses a target that resolves to the source. Topic changes raise `revision` and `updated_at`.
- [ ] **Step 4:** Run the tests. Expected: PASS. Commit `feat: edit entries and topics, delete with undo`.

---

### Task 2: Remaining filters and exports

**Files:**
- Create: `cybernews/export.py`
- Modify: `cybernews/index.py`
- Test: `tests/test_index.py`, `tests/test_export.py`

**Interfaces:**
- Produces, in `index.py`: `SCHEMA = 2`; `Filters` gains `organizations`, `publishers`, `audience`, `grade_levels: list[str]` and `status: Literal["active","deleted","failed_draft","passage_missing","duplicate"] = "active"`; `Row` gains `deleted: bool`, `passage_missing: bool`, `incident_id: str | None`; `facets()` returns a key for every list filter
- Produces, in `export.py`: `entries_csv(entries: list[Entry], topics: dict[str, Topic]) -> bytes`, `entries_json(entries, topics) -> bytes`

- [ ] **Step 1: Write failing tests**
  - `test_deleted_entries_only_show_when_asked`: `search()` omits a deleted entry; `Filters(status="deleted")` returns only it; `has_url` is False for its link; it contributes nothing to `facets()`.
  - `test_deleted_entry_is_not_the_original_of_a_duplicate`: delete the older of two entries with one link; the newer has `duplicate_of is None`.
  - `test_each_new_filter`: parametrize over the four list filters, one matching and one non-matching entry each.
  - `test_status_filters`: each status returns only its entry.
  - `test_index_from_plan_1_is_rebuilt`: a file with `user_version = 1` is rebuilt on opening.
  - In `test_export.py`:

```python
@pytest.mark.parametrize("title", ["=HYPERLINK(1)", "+1", "-1", "@x", "\t=1"])
def test_csv_cells_cannot_run_as_formulas(title):
    data = entries_csv([make_entry(title=title)], {}).decode("utf-8-sig")
    assert next(csv.DictReader(io.StringIO(data)))["Title"] == "'" + title

def test_csv_opens_in_excel_with_accents():
    assert entries_csv([make_entry(title="Café")], {}).startswith(b"\xef\xbb\xbf")

def test_json_has_topic_names_but_no_drafts():
    record = json.loads(entries_json([make_entry(topic_ids=["starter-ransomware"])], TOPICS))[0]
    assert record["topics"] == ["Ransomware"] and "drafts" not in record
```

- [ ] **Step 2:** Run both files. Expected: FAIL.
- [ ] **Step 3: Implement.** CSV columns: Title, Kind, Publisher, Published, Added, Topics, Organizations, Sectors, Attack types, Audience, Grade levels, Tags, Overview, Key facts, Lessons, Notes, Link, Id. Join lists with `; `.
- [ ] **Step 4:** Run the tests. Expected: PASS. Commit `feat: add remaining filters and exports`.

---

### Task 3: Edit, delete and export in the Library

**Files:**
- Create: `app_pages/entry.py`
- Modify: `app_pages/library.py`, `cybernews/ui.py`
- Test: `tests/test_app.py`

**Interfaces:**
- Consumes: Tasks 1 and 2
- Produces: `entry.show(entry: Entry, store: Store, index: Index) -> None`

Before starting, the implementer loads the `developing-with-streamlit` skill.

- [ ] **Step 1: Write failing tests**
  - Edit, change title and one key-fact statement, Save: the stored entry has both, `revision == 2`, and the page marks those fields "edited".
  - Clearing a key fact's statement removes that fact. Its passage is shown but is not an input.
  - If the stored entry changes between opening the form and saving, nothing is saved. The page shows each differing field, with both versions, and buttons "Save my version" and "Keep the other version". Each button leaves the version it names; "Save my version" changes only the fields the user changed.
  - Delete shows "Deleted. Undo"; Undo restores the entry. Status "Deleted" lists deleted entries, with a Restore button.
  - The date filter offers "Choose dates", which shows a from and to picker.
  - "Download CSV" and "Download JSON" contain only the filtered entries.
  - `AI_NOTICE` reads `Summaries are written by AI and can be wrong, even when the models agree.`
- [ ] **Step 2:** Run `conda run -n cybernews pytest -q tests/test_app.py`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** Use one `st.form`. Comma-separated text boxes for lists, one line per lesson, a multiselect for topics. Keep the revision being edited in session state. Build downloads with a function passed to `st.download_button`, so files are only made when asked for.
- [ ] **Step 4:** Run the whole suite. Expected: PASS. Commit `feat: edit, delete and export from the Library`.

---

### Task 4: Topics page

**Files:**
- Create: `app_pages/topics.py`
- Modify: `streamlit_app.py`
- Test: `tests/test_app.py`

**Interfaces:**
- Consumes: Task 1's topic methods, `Index.search`

- [ ] **Step 1: Write failing tests**
  - Suggested topics are listed first, marked "new", each with Approve, Rename and Merge.
  - Each active topic shows its description and number of entries.
  - Renaming to a name in use changes nothing and offers to merge with that topic.
  - After merging, the Library shows the entry under the remaining topic, and the merged topic is gone from the filter.
  - A new topic can be added, and is among the topics given to models for the next entry.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3: Implement.** Merging states how many entries it affects and asks for a second click.
- [ ] **Step 4:** Run the whole suite. Expected: PASS. Commit `feat: add Topics page`.

---

### Task 5: Read again

**Files:**
- Modify: `cybernews/jobs.py`, `cybernews/runner.py`, `cybernews/edits.py`, `app_pages/entry.py`, `app_pages/add.py`
- Test: `tests/test_jobs.py`, `tests/test_runner.py`, `tests/test_edits.py`, `tests/test_app.py`

**Interfaces:**
- Produces: `JobQueue.add_reread(entry: Entry, download: bool) -> Job` (kinds `reread_page`, `reread_text`; returns the unfinished job if there is one); `edits.replace_reading(current: Entry, new: Entry) -> Entry`

- [ ] **Step 1: Write failing tests**

```python
def test_reading_again_keeps_what_the_user_changed(sample_entry):
    mine = apply_edits(sample_entry, {"title": "Mine", "user_notes": "Note"})
    mine = mine.model_copy(update={"incident_id": "i1"})
    result = replace_reading(mine, make_entry(title="New", publisher="New publisher"))
    assert (result.title, result.publisher) == ("Mine", "New publisher")
    assert (result.user_notes, result.incident_id) == ("Note", "i1")
    assert (result.id, result.created_at, result.origin) == (mine.id, mine.created_at, mine.origin)
```

  In `test_runner.py`:
  - A reread updates the entry to revision 2, creates no second entry, and replaces the source text only for `reread_page`.
  - If the download fails, or too few drafts succeed, the entry and source files are byte-for-byte unchanged and the job needs attention.
  - An edit saved while the reread is running survives it.
  - A reread of an entry deleted meanwhile finishes with a message and does not restore it.
  - A runner stopped after saving but before finishing leaves one entry when run again.

  In `test_app.py`:
  - An entry with a link offers "Download the page again" and "Use the saved text"; one without offers only the second.
  - On the Add page, a failed reread shows Retry and Remove but no paste box.
  - Any waiting job can be removed.

- [ ] **Step 2:** Run the four files. Expected: FAIL.
- [ ] **Step 3: Implement.** On `RevisionConflict`, load again and reapply, up to 3 times. Choose behavior by job kind before the "already saved" check in `_process`.
- [ ] **Step 4:** Run the whole suite. Expected: PASS. Commit `feat: read an entry again`.

---

### Task 6: Search by meaning

**Files:**
- Modify: `cybernews/llm.py`, `cybernews/settings.py`, `cybernews/index.py`, `cybernews/runner.py`, `cybernews/ui.py`, `app_pages/settings.py`, `app_pages/library.py`, `requirements.txt` (`numpy==2.5.5`)
- Test: matching test files; `FakeLLM.embed` in `tests/conftest.py`

**Interfaces:**
- Produces, in `llm.py`: `LLM.embed(model: str, texts: list[str], purpose: Literal["document","query"]) -> list[list[float]]`, `embedding_models(models) -> list[ModelInfo]` (capability `embedding`)
- Produces: `Settings.embedding_model: str | None = None`
- Produces, in `index.py`: `Index.missing_vectors(model: str) -> list[tuple[str, str]]` (entry id, text), `Index.save_vectors(model: str, vectors: dict[str, tuple[str, list[float]]]) -> None` (id to text and vector), `Index.related(vector: list[float], model: str, filters: Filters = Filters(), limit: int = 10) -> list[Row]`
- Produces, in `ui.py`: `query_vector(settings: Settings, text: str) -> list[float] | None` (cached; None if unavailable)

- [ ] **Step 1: Look up** in each model card on ollama.com how `embeddinggemma`, `mxbai-embed-large` and `nomic-embed-text` expect queries and documents to be prefixed. Record the sources in a comment. Families not in the table get no prefix.
- [ ] **Step 2: Write failing tests**
  - `embed` posts to `/api/embed` with `truncate: True` and adds the query or document prefix for a known family.
  - `related` returns the closest first, obeys filters, and leaves out deleted entries.
  - `test_vectors_of_two_models_are_never_compared`: vectors saved for `a` give no results for model `b`, and every entry is missing for `b`.
  - Changing only an entry's topic or incident does not make its vector missing; changing its overview does.
  - The runner saves missing vectors after its jobs, and also when there are no jobs. A failing embedding model is logged and does not stop or fail any job.
  - Library: word matches first, then "Related by meaning" without repeats. With no embedding model, that list is absent. With Ollama stopped, a note says only words were searched.
  - Settings: the dropdown lists only embedding models and "None: search by words only"; cloud ones carry the cloud label; saving one starts the runner.
- [ ] **Step 3:** Run the tests. Expected: FAIL.
- [ ] **Step 4: Implement.** One vector per entry, from its title, overview and key-fact statements. Store as float32 bytes with a hash of the text, and compare with numpy cosine similarity. Send 16 texts per request. If vectors are missing, the Library says how many and offers "Prepare now".
- [ ] **Step 5:** Run the whole suite. Expected: PASS. Commit `feat: add search by meaning`.

---

### Task 7: Reports of the same event

**Files:**
- Create: `cybernews/incidents.py`
- Modify: `cybernews/models.py`, `cybernews/store.py`, `cybernews/index.py`, `cybernews/prompts.py`, `cybernews/jobs.py`, `cybernews/runner.py`, `app_pages/library.py`, `app_pages/entry.py`
- Test: `tests/test_incidents.py`, `tests/test_store.py`, `tests/test_index.py`, `tests/test_runner.py`, `tests/test_app.py`

**Interfaces:**
- Produces, in `models.py`: `Incident(id, name, status: Literal["active","merged"], merged_into: str | None, revision, updated_at)`
- Produces, in `store.py`: `incidents()`, `save_incident(incident)`, `resolved_incidents() -> dict[str, Incident]`; `fingerprint` includes `incidents`
- Produces, in `incidents.py`:
  - `candidates(entry: Entry, entries: list[Entry], related_ids: list[str]) -> list[Entry]`
  - `file_entry(entry: Entry, store: Store, llm: LLM, settings: Settings, related_ids: list[str]) -> None`
  - `join(store, entry_id, other_id) -> None`, `split(store, entry_id) -> None`, `dismiss(store, entry_id, other_id) -> None`

- [ ] **Step 1: Write failing tests**

```python
def test_candidates_need_a_reason_and_a_close_date():
    new = make_entry("2026-12-25-aaaaaaaa", published_on=date(2026, 12, 20))
    def other(id, **changes): return make_entry(f"2026-12-25-{id}", **changes)
    same_org = other("bbbbbbbb", published_on=date(2026, 12, 1))
    too_old = other("cccccccc", published_on=date(2026, 9, 1))
    unknown_date = other("dddddddd", published_on=None)
    similar = other("eeeeeeee", organizations=["Elsewhere"])
    unrelated = other("ffffffff", organizations=["Elsewhere"])
    standard = other("99999999", kind="standard")
    everything = [new, same_org, too_old, unknown_date, similar, unrelated, standard]
    assert {e.id for e in candidates(new, everything, [similar.id])} == {same_org.id, unknown_date.id, similar.id}
```

  (`make_entry` gains `organizations=["Example State"]` as a default.)
  - Primary answers "yes": both entries share an incident, named after the earlier entry's title.
  - "unsure": both stay separate; the new entry lists the other in `incident_suggestions`.
  - "no": nothing changes. An answer about an id that was not asked about is ignored.
  - Yes to entries in two different incidents: the entry joins neither, and both become suggestions.
  - The model fails: the entry is still saved, ungrouped, and the job is `done`.
  - `dismiss` removes the suggestion and records it on both entries in `not_same_event`; that pair is never a candidate again.
  - `split` clears `incident_id`, adds it to `edited_fields`, and the entry is never regrouped automatically.
  - `join` of two incidents marks one as merged; every entry resolves to the other.
  - A `group` job checks every ungrouped `news` entry once.
  - Library: a "Group by event" switch shows one row per event with a Sources count; ungrouped entries count as 1. The entry page lists the other reports and offers "Same event", "Different event", "Not part of this event" and a way to pick another entry to join.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3: Implement.** Close dates are within 60 days; an unknown date passes. A reason is a shared organization, ignoring case, or being one of the 5 closest by meaning. Send at most 5 candidates in one request (title, date, organizations, overview) and get `same_event: "yes" | "no" | "unsure"` for each. The prompt says that the same kind of attack, or the same attacker, is not the same event. Run after the entry is saved. Offer "Check older entries for shared events" in the event view.
- [ ] **Step 4:** Run the whole suite. Expected: PASS. Commit `feat: group reports of the same event`.

---

### Task 8: Writing and checking a brief

**Files:**
- Create: `cybernews/briefs.py`
- Modify: `cybernews/models.py`, `cybernews/store.py`, `cybernews/pipeline.py`, `cybernews/prompts.py`, `cybernews/index.py`
- Test: `tests/test_briefs.py`, `tests/test_store.py`

**Interfaces:**
- Produces, in `models.py`:
  - `SECTIONS`: `what_happened`, `patterns`, `changes_over_time`, `source_disagreements`, `gaps`, `learning_standards`
  - `BriefPoint(text: str, cites: list[int], problems: list[str])`
  - `BriefSource(number: int, entry_id: str, event: int | None, title, kind, publisher, published_on, url, overview: str, facts: list[KeyFact])`
  - `BriefRequest(id, series_id, version: int, title: str, question: str | None, topic_id: str | None, date_from, date_to, entry_ids: list[str], excluded_ids: list[str], primary_only: bool)`
  - `Brief`: every `BriefRequest` field, plus `format_version`, `created_at`, `sections: dict[str, list[BriefPoint]]`, `sources: list[BriefSource]`, `draft_models: list[str]`, `failed_models: list[str]`, `primary_model: str`, `read_in_groups: bool`
- Produces, in `store.py`: `save_brief(brief)`, `briefs() -> list[Brief]` (newest first), `brief(id) -> Brief`
- Produces, in `index.py`: `search(..., any_word: bool = False)`
- Produces, in `briefs.py`:
  - `Proposal(row: Row, ticked: bool, is_new: bool)`; `propose(index, settings, question, topic_id, date_from, date_to, vector, previous: Brief | None = None) -> list[Proposal]`
  - `write(llm, settings, request: BriefRequest, entries: list[Entry], on_state) -> Brief`
  - `check_points(sections, sources) -> None`
  - `changed_sources(brief: Brief, entries: dict[str, Entry]) -> dict[int, Literal["changed","deleted"]]`

- [ ] **Step 1: Write failing tests**
  - `propose` for a topic returns every entry in it and the date range, all ticked.
  - `propose` for a question combines any-word matches and matches by meaning, returns at most 30 and ticks the top 10. It works with `vector=None`.
  - `propose` with a previous brief: its entries stay ticked, its exclusions stay unticked, and unseen matches are ticked with `is_new`. A previously selected entry is included even if it no longer matches, unless deleted.
  - Three entries, two sharing an incident: those two have the same `event`, the prompt puts them inside one event, and `event` is None for a standard.
  - Checks:

```python
def problems(text, cites, section="what_happened"):
    sections = {section: [BriefPoint(text=text, cites=cites, problems=[])]}
    check_points(sections, SOURCES)  # source 1 says "1,200 students" and "$4.5 million"; source 2 has no numbers
    return sections[section][0].problems

def test_brief_checks():
    assert problems("It affected 1200 students.", [1]) == []
    assert problems("It affected 1,300 students.", [1]) == ["Number not found in the cited sources: 1,300"]
    assert problems("It affected 1,200 students.", [2]) == ["Number not found in the cited sources: 1,200"]
    assert problems("Schools were hit.", []) == ["No source cited"]
    assert problems("Schools were hit.", [1, 9]) == ["Cites a source that was not selected: 9"]
    assert problems("Nothing covers small colleges.", [], "gaps") == []
```

  - A point in another section that cites only standards moves to `learning_standards`.
  - `primary_only=True` makes one model call and no merge.
  - One of three drafts fails: the brief is written and `failed_models` names it. Two fail: `NotEnoughDrafts`.
  - With a small `max_chars` on the fake model, every selected entry's title reaches every draft model, numbers match `sources`, and `read_in_groups` is True.
  - `changed_sources`: a change to topics, incident, notes or revision only gives `{}`. A changed statement, passage, title or link gives `"changed"`. A deleted or missing entry gives `"deleted"`.
  - A brief saved, then its entry edited: the brief's `sources` are unchanged.
- [ ] **Step 2:** Run `conda run -n cybernews pytest -q tests/test_briefs.py`. Expected: import failure.
- [ ] **Step 3: Implement.**
  - First rename the size-limiting helpers in `pipeline.py` that briefs share (`limits`, `shrinking`, `unwrap`), with no change in behavior and the suite passing.
  - Combine word and meaning rankings by reciprocal rank, `1 / (60 + rank)`.
  - Number sources by event, then date. Give models titles, dates, overviews and facts, not whole sources.
  - Fill groups up to the model's limit, keeping an event's entries together when they fit. Combine group results with the same form and the original numbers.
  - The merge gets the drafts first, then as many cited facts as fit.
  - Compare numbers as digits with commas removed, against the cited sources' titles, dates, overviews, facts and passages. Ignore list numbering and citation marks.
  - The prompt says: use only the given entries; count an event once however many reports it has; describe a pattern only if at least two events support it; put standards only in their own section; leave a section empty rather than pad it.
- [ ] **Step 4:** Run the whole suite. Expected: PASS. Commit `feat: write and check briefs`.

---

### Task 9: Briefs in the queue, and Markdown export

**Files:**
- Modify: `cybernews/jobs.py`, `cybernews/runner.py`, `cybernews/export.py`, `app_pages/add.py`
- Test: `tests/test_jobs.py`, `tests/test_runner.py`, `tests/test_export.py`

**Interfaces:**
- Produces: `JobQueue.add_brief(request: BriefRequest) -> Job` (kind `brief`, `entry_id` is the brief id, request saved as `<job id>.json`); `brief_markdown(brief: Brief) -> str`

- [ ] **Step 1: Write failing tests**
  - A queued brief is claimed before links that were already waiting.
  - A finished job leaves one brief file. Running again after an interruption just before finishing leaves one.
  - A failed merge needs attention; Retry writes the brief from the same request.
  - If every selected entry was deleted meanwhile, the job needs attention and says so. If some were, the brief is written from the rest and lists only those.
  - Markdown has the title, date, question, notice, each non-empty section with `[1][4]` citations, each flag, and a numbered source list with links. A source title of `<b>[x](javascript:alert(1))` produces neither HTML nor a working link; only `http` and `https` addresses are linked.
  - The Add page does not list brief jobs; the Briefs page does.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the whole suite. Expected: PASS. Commit `feat: process briefs in the background and export them`.

---

### Task 10: Briefs page

**Files:**
- Create: `app_pages/briefs.py`
- Modify: `streamlit_app.py`, `app_pages/library.py`
- Test: `tests/test_app.py`

**Interfaces:**
- Consumes: Tasks 6, 8 and 9

```text
Briefs
[ New brief ]
 About:  (o) A topic  ( ) A question    [ Education sector v ]   Dates [ Any time v ]
 12 entries covering 9 events                    [ ] Primary model only (faster)
 [x] University outages        3 reports
     [x] 2026-12-20  Example News   ...
 [x] ...
                                        [ Write brief ]
------------------------------------------------------
Attacks on schools     version 2 of 2     3 new matching entries   [ Refresh ]
 What happened
  - ...  [1][4]
    ! Number not found in the cited sources: 1,300
 Sources
  1. Example News, 2026-12-20, "..."   [Open entry]   Source entry has changed
```

- [ ] **Step 1: Write failing tests**
  - Choosing a topic lists its entries grouped by event. Unticking one, then "Write brief", queues a request with it in `excluded_ids`.
  - "Write brief" is disabled when nothing is ticked.
  - "Create brief from these" in the Library opens this page with exactly the filtered entries ticked, and the search text as the question.
  - A saved brief shows its six sections (empty ones omitted), citations, flags, the notice, the models used, failed drafts, and a note if it was read in groups.
  - Each source has a link that opens the Library with `entry=<that entry's id>`.
  - A deleted or changed source is labelled, and its stored facts still show.
  - Refresh shows old exclusions unticked and new matches ticked and marked "new". Writing makes version 2 in the same series; version 1 can still be opened and is unchanged.
  - Web text in a brief is never treated as formatting.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3: Implement.** Use `st.page_link` with `query_params` for source links. Show progress with the same refreshing approach as the Add page; share that code rather than copy it.
- [ ] **Step 4:** Run the whole suite. Expected: PASS. Commit `feat: add Briefs page`.

---

### Task 11: Real-world check

**Files:**
- Create: `docs/checks/plan-2.md` (results; no article text)

Use a temporary folder and a temporary `CYBERNEWS_HOME`, never the owner's collection.

- [ ] **Step 1:** Make a test collection: the six links in `notes.txt`, plus public reports chosen so that at least two cover one event and at least two cover different attacks of the same kind.
- [ ] **Step 2: Events.** Expected: the two reports of one event are grouped or suggested; no reports of different events are grouped. If any are, change the prompt and rerun.
- [ ] **Step 3: Meaning.** Run 5 searches whose words do not appear in the entry wanted. Record where it ranks for each installed embedding model.
- [ ] **Step 4: Briefs.** Write one from a topic and one from a typed question, with local models. Record the time. Compare every point with its cited facts, and record wrong points, wrong citations and false or missed flags.
- [ ] **Step 5:** Write one with "Primary model only" and one with an 8K-context draft model. Expected: both finish; the second says it was read in groups.
- [ ] **Step 6:** Edit an entry, read it again, delete it and undo. Expected: edits survive, and the briefs that cite it show the right notes.
- [ ] **Step 7:** In a browser, open every source link in one brief. Expected: each opens the right entry. Look at each new page.
- [ ] **Step 8:** Open a collection made by plan 1's code. Expected: same entries, no errors. Delete the index and reopen. Expected: the same entries, and meaning search returns after "Prepare now".
- [ ] **Step 9:** Run the owner's registry check if available; otherwise record that it is missing. Confirm that no community Streamlit components are used.
- [ ] **Step 10:** Commit `docs: record plan 2 checks`.
