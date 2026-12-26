from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from cybernews import prompts
from cybernews.briefs import changed_sources, check_points, propose, write
from cybernews.edits import apply_edits
from cybernews.index import Index
from cybernews.llm import ModelMissing, PromptTooLong
from cybernews.models import SECTIONS, BriefPoint, BriefSource, KeyFact, Summary
from cybernews.pipeline import MergeFailed, NotEnoughDrafts
from tests.conftest import NOW, make_brief, make_entry, make_request


def entry(letter, **changes):
    changes.setdefault("title", f"Title {letter}")
    return make_entry(f"2026-12-25-{letter * 8}", canonical_url=letter, **changes)


# Choosing entries


@pytest.fixture
def index(store, tmp_path):
    index = Index(tmp_path / "index.sqlite")

    def fill(*entries):
        for e in entries:
            store.save_new(e, "text")
        index.sync(store)
        return index

    index.fill = fill
    return index


def choose(index, settings, **options):
    values = dict(question=None, topic_id=None, date_from=None, date_to=None, vector=None) | options
    return propose(index, settings, **values)


def shown(proposals):
    return {p.row.title[-1]: (p.ticked, p.is_new) for p in proposals}


def test_topic_brief_starts_with_every_entry_in_it(index, settings):
    ransomware = {"topic_ids": ["starter-ransomware"]}
    index.fill(entry("a", **ransomware), entry("b", **ransomware, published_on=date(2025, 1, 1)), entry("c"))
    assert shown(choose(index, settings, topic_id="starter-ransomware")) == {"a": (True, False), "b": (True, False)}
    recent = choose(index, settings, topic_id="starter-ransomware", date_from=date(2026, 1, 1))
    assert shown(recent) == {"a": (True, False)}


def test_question_combines_words_and_meaning(index, settings):
    index.fill(entry("a", tags=["hospital"]), entry("b", tags=["clinic"]), entry("c"))
    settings = settings.model_copy(update={"embedding_model": "e1"})
    question = "How are hospitals attacked?"
    assert set(shown(choose(index, settings, question=question))) == {"a"}
    vectors = {id: (text, [1.0, 0.0] if "bbbb" in id else [0.0, 1.0]) for id, text in index.missing_vectors("e1")}
    index.save_vectors("e1", vectors)
    found = choose(index, settings, question=question, vector=[1.0, 0.0])
    assert set(shown(found)) == {"a", "b", "c"} and found[-1].row.title == "Title c"


def test_question_offers_thirty_and_ticks_ten(index, settings):
    index.fill(*[make_entry(f"2026-12-25-{n:08}", canonical_url=str(n)) for n in range(35)])
    found = choose(index, settings, question="portal")
    assert len(found) == 30 and [p.ticked for p in found] == [True] * 10 + [False] * 20


def test_refresh_remembers_what_was_chosen(index, store, settings, fake_llm):
    ransomware = {"topic_ids": ["starter-ransomware"]}
    a, b, c, gone = entry("a"), entry("b", **ransomware), entry("c", **ransomware), entry("d", **ransomware)
    index.fill(a, b, c, gone)
    store.set_deleted(gone.id, True)
    request = make_request([a.id, gone.id], excluded_ids=[b.id], topic_id="starter-ransomware", question=None)
    brief = write(fake_llm, settings, request, [a, gone], lambda s: None)
    index.sync(store)
    found = choose(index, settings, topic_id="starter-ransomware", previous=brief)
    # "a" has left the topic since, but was chosen; "d" was deleted.
    assert shown(found) == {"a": (True, False), "b": (False, False), "c": (True, False)}


# Writing


@pytest.fixture
def brief(fake_llm, settings):
    def brief(*entries, **options):
        request = make_request([e.id for e in entries], **options)
        return write(fake_llm, settings, request, list(entries), lambda s: None)

    return brief


def test_reports_of_one_event_are_given_together(brief, fake_llm):
    a = entry("a", incident_id="i1", published_on=date(2026, 12, 3))
    b = entry("b", published_on=date(2026, 12, 2))
    c = entry("c", incident_id="i1", published_on=date(2026, 12, 1))
    d, e = entry("d", kind="standard"), entry("e", kind="report")
    result = brief(d, a, e, b, c)
    assert [(s.title[-1], s.event) for s in result.sources] == [("c", 1), ("a", 1), ("b", 2), ("e", None), ("d", None)]
    assert [s.number for s in result.sources] == [1, 2, 3, 4, 5]
    text = fake_llm.text_sent_to("m2")
    first_event = text[text.index('<event number="1">') : text.index("</event>")]
    assert "Title c" in first_event and "Title a" in first_event and "Title b" not in first_event


def test_three_drafts_are_merged(brief, fake_llm):
    result = brief(entry("a"))
    assert [m for m, _, _ in fake_llm.calls] == ["m1", "m2", "m3", "m1", "m1"]  # the last two combine and summarize
    assert result.sections["what_happened"] == [BriefPoint(text="A portal went offline.", cites=[1], problems=[])]
    assert (result.draft_models, result.failed_models, result.read_in_groups) == (["m1", "m2", "m3"], [], False)


def test_primary_only_is_one_reading(brief, fake_llm):
    result = brief(entry("a"), primary_only=True)
    assert [m for m, _, _ in fake_llm.calls] == ["m1", "m1"] and result.draft_models == ["m1"]


def test_one_failed_draft_is_named(brief, fake_llm):
    fake_llm.fail("m2")
    assert brief(entry("a")).failed_models == ["m2"]


def test_too_few_drafts_or_a_failed_merge_stops(brief, fake_llm):
    fake_llm.merge_fails = True
    with pytest.raises(MergeFailed):
        brief(entry("a"))
    fake_llm.fail("m2", "m3")
    with pytest.raises(NotEnoughDrafts):
        brief(entry("a"))


@pytest.mark.parametrize("small", ["context", "refusal"])
def test_large_selection_is_read_in_groups(brief, fake_llm, small):
    long = Summary(overview="Long. " * 100, key_facts=[KeyFact(statement="Fact. " * 60, passage="p")] * 6)
    entries = [entry(c, summary=long, organizations=["é" * 10]) for c in "abcdef0123"]
    if small == "context":
        for m in fake_llm.models:
            m.context_length = 4096
    else:
        fake_llm.max_chars = 9000
    result = brief(*entries)
    assert result.read_in_groups
    for model in ("m1", "m2", "m3"):
        sent = fake_llm.text_sent_to(model)
        for s in result.sources:
            assert f'<entry number="{s.number}">\nTitle: {s.title}' in sent


def test_one_huge_event_is_still_read(brief, fake_llm):
    fake_llm.max_chars = 6000
    long = Summary(overview="Long. " * 300, key_facts=[])
    result = brief(*[entry(c, summary=long, incident_id="i1") for c in "abcdef"])
    sent = fake_llm.text_sent_to("m2")
    assert all(f'<entry number="{n}">' in sent for n in range(1, 7)) and {s.event for s in result.sources} == {1}


def test_brief_keeps_its_own_copy_of_the_facts(brief, store):
    a = entry("a")
    store.save_new(a, "text")
    result = brief(a)
    store.save_brief(result)
    store.update(apply_edits(a, {"summary.key_facts": []}))
    assert store.brief(result.id).sources[0].facts == a.summary.key_facts


# Checks


def source(number, statement, kind="news"):
    return BriefSource(
        number=number, entry_id=str(number), event=number, title="T", kind=kind, publisher=None,
        published_on=date(2026, 12, 5), url=None, overview="O", facts=[KeyFact(statement=statement, passage="")],
    )  # fmt: skip


SOURCES = [
    source(1, "It reached 1,200 students and cost $4.5 million."),
    source(2, "Schools were hit."),
    source(3, "Grade 6 covers passwords.", kind="standard"),
]


def problems(text, cites, section="what_happened"):
    sections = {section: [BriefPoint(text=text, cites=cites, problems=[])]}
    check_points(sections, SOURCES)
    return sections[section][0].problems


def test_brief_checks():
    assert problems("It affected 1200 students.", [1]) == []
    assert problems("It cost $4.5 million, on December 5, 2026.", [1]) == []
    assert problems("It affected 1,300 students.", [1]) == ["Number not found in the cited sources: 1,300"]
    assert problems("It affected 1,200 students.", [2]) == ["Number not found in the cited sources: 1,200"]
    assert problems("Schools were hit.", []) == ["No source cited"]
    assert problems("Schools were hit.", [1, 9]) == ["Cites a source that was not selected: 9"]
    assert problems("Nothing covers small colleges.", [], "gaps") == []


def test_citation_marks_in_the_text_become_citations():
    sections = {"patterns": [BriefPoint(text="Schools were hit [2], [1, 2].", cites=[], problems=[])]}
    check_points(sections, SOURCES)
    assert sections["patterns"] == [BriefPoint(text="Schools were hit.", cites=[1, 2], problems=[])]


def test_standards_are_never_presented_as_events():
    sections = {
        "what_happened": [
            BriefPoint(text="Grade 6 covers passwords.", cites=[3], problems=[]),
            BriefPoint(text="Schools were hit.", cites=[2, 3], problems=[]),
        ]
    }
    check_points(sections, SOURCES)
    assert [p.cites for p in sections["what_happened"]] == [[2, 3]]
    assert [p.cites for p in sections["learning_standards"]] == [[3]]


# Afterwards


def test_only_changes_to_what_was_relied_on_count(brief):
    a = entry("a")
    result = brief(a)

    def after(e):
        return changed_sources(result, {e.id: e})

    moved = a.model_copy(update={"topic_ids": ["x"], "incident_id": "i", "user_notes": "n", "revision": 9})
    assert after(a) == after(moved) == {}
    fact = a.summary.key_facts[0]
    for changes in (
        {"title": "New"},
        {"summary.key_facts": [fact.model_copy(update={"statement": "New"})]},
        {"summary.key_facts": [fact.model_copy(update={"passage": "New"})]},
    ):
        assert after(apply_edits(a, changes)) == {1: "changed"}
    assert after(a.model_copy(update={"url": "https://example.com/other"})) == {1: "changed"}
    assert after(a.model_copy(update={"deleted": True})) == {1: "deleted"}


def test_newest_brief_comes_first(brief, store):
    first, second = brief(entry("a")), brief(entry("a"))
    for b in (second, first):
        store.save_brief(b)
    (store.path / "briefs" / "half.json").write_text("{")
    assert [b.id for b in store.briefs()] == [second.id, first.id]


def test_refreshing_a_hand_picked_brief_adds_nothing(index, settings, brief):
    a, b = entry("a"), entry("b")
    index.fill(a, b)
    old = brief(a, question=None)
    assert shown(choose(index, settings, previous=old)) == {"a": (True, False)}


def test_mentioning_an_entry_by_number_is_a_citation_not_a_figure():
    text = "Entry 1 gives 1,200 students, while entries 2 and 3 give none."
    sections = {"source_disagreements": [BriefPoint(text=text, cites=[1])]}
    check_points(sections, SOURCES)
    assert sections["source_disagreements"] == [BriefPoint(text=text, cites=[1, 2, 3], problems=[])]


def test_models_are_told_the_skills_in_a_standard(brief, fake_llm):
    result = brief(entry("a", kind="standard", skills=["password safety"], grade_levels=["6 to 8"]))
    assert "Skills: password safety" in fake_llm.text_sent_to("m2") and "6 to 8" in fake_llm.text_sent_to("m2")
    assert (result.sources[0].skills, result.sources[0].grade_levels) == (["password safety"], ["6 to 8"])


def test_dense_entry_does_not_cut_the_entries_after_it(brief, fake_llm):
    """The first entry needs more room than its length suggests; the others must still be read whole."""
    original = fake_llm.chat_json

    def chat_json(model, system, user, schema, num_ctx):
        if "Dense" in user and len(user) > 2500:
            raise PromptTooLong("too long")
        return original(model, system, user, schema, num_ctx)

    fake_llm.chat_json = chat_json
    dense = Summary(overview="Dense.", key_facts=[KeyFact(statement=f"Dense fact {n}. " * 10, passage="") for n in range(40)])
    plain = [entry(c, summary=Summary(overview="Plain. " * 60 + f"End of {c}.", key_facts=[])) for c in "bcdef0123456789"]
    result = brief(entry("a", summary=dense, published_on=date(2020, 1, 1)), *plain)
    for model in ("m1", "m2", "m3"):
        sent = "\n".join(u for m, s, u in fake_llm.calls if m == model and s == prompts.brief_draft())
        assert all(f"End of {c}." in sent for c in "bcdef0123456789")
    assert result.shortened == [1] and result.read_in_groups


def test_entry_missing_from_this_computer_is_not_called_deleted(brief):
    assert changed_sources(brief(entry("a")), {}) == {1: "missing"}


def test_older_entries_that_match_later_are_not_called_new(index, settings):
    index.fill(entry("a"), entry("b"))
    asked = NOW + timedelta(hours=1)
    request = make_request([entry("a").id], question=None, topic_id="starter-ransomware")
    index.fill(
        entry("c", topic_ids=["starter-ransomware"], created_at=NOW - timedelta(days=1)),
        entry("d", topic_ids=["starter-ransomware"], created_at=asked + timedelta(minutes=1)),
    )
    previous = SimpleNamespace(**request.model_dump() | {"asked_at": asked, "created_at": asked + timedelta(hours=1)})
    found = choose(index, settings, topic_id="starter-ransomware", previous=previous)
    assert {p.row.title[-1]: (p.ticked, p.is_new, p.is_late) for p in found} == {
        "a": (True, False, False),
        "c": (True, False, True),
        "d": (True, True, False),
    }


@pytest.mark.parametrize("points, left_out", [(2, False), (400, True)])
def test_points_left_out_before_combining_are_recorded(fake_llm, settings, points, left_out):
    fake_llm.brief = {"patterns": [{"text": f"Point {n}. " + "word " * 30, "sources": [1]} for n in range(points)]}
    brief = write(fake_llm, settings, make_request([entry("a").id]), [entry("a")], lambda state: None)
    assert brief.points_left_out == left_out


def test_model_removed_before_a_brief_is_named(fake_llm, settings):
    fake_llm.models = [m for m in fake_llm.models if m.name != "m2"]
    with pytest.raises(ModelMissing, match="m2 is not installed"):
        write(fake_llm, settings, make_request([entry("a").id]), [entry("a")], lambda state: None)


def test_points_left_out_between_groups_are_recorded(fake_llm, settings):
    entries = [entry(x, summary=Summary(overview="word " * 3000)) for x in "abc"]
    fake_llm.brief = {"patterns": [{"text": f"Point {n}. " + "word " * 30, "sources": [1]} for n in range(400)]}
    request = make_request([e.id for e in entries], primary_only=True)
    brief = write(fake_llm, settings, request, entries, lambda state: None)
    assert brief.read_in_groups and brief.points_left_out


def test_executive_summary_is_written_last_and_checked(fake_llm, settings):
    fake_llm.sentences.append({"text": "It cost 99 dollars [1].", "points": [1], "sources": []})
    brief = write(fake_llm, settings, make_request([entry("a").id]), [entry("a")], lambda state: None)
    first, second = brief.executive_summary
    assert (first.text, first.cites, first.problems) == ("One portal failed.", [1], [])
    assert (second.text, second.cites) == ("It cost 99 dollars.", [1]) and "99" in second.problems[0]
    model, system, user = fake_llm.calls[-1]
    assert model == "m1" and prompts.BRIEF_SUMMARY in system and "A portal went offline." in user


def test_failed_executive_summary_does_not_lose_the_brief(fake_llm, settings):
    fake_llm.summary_fails = True
    brief = write(fake_llm, settings, make_request([entry("a").id]), [entry("a")], lambda state: None)
    assert brief.executive_summary == [] and brief.sections["what_happened"]


@pytest.mark.parametrize(
    "text, flagged",
    [
        ("It began on December 28, 2025.", "December 28, 2025"),
        ("It began on 28 December 2025.", "28 December 2025"),
        ("It began in December 2025.", "December 2025"),
        ("It began on December 28.", None),
        ("It began in January 2025.", None),
        ("The trial starts on May 4, 2025.", None),  # the source says so
    ],
)
def test_event_dated_after_its_reports_is_flagged(text, flagged):
    source = make_brief().sources[0].model_copy(
        update={"published_on": date(2025, 1, 8), "overview": "It began on December 28. The trial starts on May 4, 2025."}
    )
    point = BriefPoint(text=text, cites=[1])
    check_points({"what_happened": [point]}, [source])
    late = [p for p in point.problems if "after the cited sources" in p]
    assert late == ([f"Date is after the cited sources came out: {flagged}"] if flagged else [])


# Title, summary and points belong together


def summary_calls(fake_llm):
    return [user for _, system, user in fake_llm.calls if prompts.BRIEF_SUMMARY in system]


def test_title_comes_from_the_summary(brief, fake_llm):
    fake_llm.brief_title = ' "Portal  outage disrupts a college." '
    result = brief(entry("a"), title="Selected entries", question=None)
    assert result.title == "Portal outage disrupts a college"
    assert "Selected entries" not in "".join(user for _, _, user in fake_llm.calls)


@pytest.mark.parametrize("written", ["Another title", ""])  # a missing one is not a problem, because it is not needed
def test_title_typed_by_the_user_is_kept(brief, fake_llm, written):
    fake_llm.brief_title = written
    result = brief(entry("a"), title="My title", own_title=True, question=None)
    assert result.title == "My title" and len(summary_calls(fake_llm)) == 1
    assert "The brief is about: My title" in fake_llm.text_sent_to("m2")


@pytest.mark.parametrize("title", ["", "word " * 40, "Attack hits 7,000 schools"])
def test_unusable_title_is_asked_for_again_and_then_not_used(brief, fake_llm, title):
    fake_llm.brief_title = title
    assert brief(entry("a"), title="Ransomware").title == "Ransomware"
    assert len(summary_calls(fake_llm)) == 2


def test_failed_summary_keeps_the_first_title_and_every_section(brief, fake_llm):
    fake_llm.summary_fails = True
    result = brief(entry("a"), title="Ransomware")
    assert result.title == "Ransomware" and list(result.sections) == list(SECTIONS)


TWO_POINTS = {
    "what_happened": [{"text": "A portal went offline for 3 days.", "sources": [1]}],
    "gaps": [{"text": "The cost is not known.", "sources": []}],
}


def test_summary_that_matches_its_points_is_written_once(brief, fake_llm):
    fake_llm.brief = TWO_POINTS
    fake_llm.sentences = [{"text": "A portal was offline for 3 days, at unknown cost.", "points": [1, 2], "sources": [1]}]
    result = brief(entry("a", title="Offline for 3 days"))
    assert len(summary_calls(fake_llm)) == 1 and result.executive_summary[0].problems == []
    assert [len(p) for p in result.sections.values()] == [1, 0, 0, 0, 0, 1, 0]


def test_summary_is_corrected_when_a_point_is_not_covered(brief, fake_llm):
    fake_llm.brief = TWO_POINTS
    fixed = [*fake_llm.sentences, {"text": "The cost is unknown.", "points": [2], "sources": [1]}]
    fake_llm.second_summary = {"title": "Better title", "sentences": fixed}
    result = brief(entry("a"))
    first, second = summary_calls(fake_llm)
    assert "Point 2 is not covered by any sentence" in second and "Point 1 is not" not in second
    assert result.title == "Better title" and len(result.executive_summary) == 2
    assert "other_points" not in result.sections


def test_point_that_stays_outside_the_summary_is_set_apart_not_lost(brief, fake_llm):
    fake_llm.brief = TWO_POINTS
    result = brief(entry("a"))
    assert [p.text for p in result.sections["other_points"]] == ["The cost is not known."]
    assert result.sections["gaps"] == [] and len(result.sections["what_happened"]) == 1


@pytest.mark.parametrize(
    "sentence, problem",
    [
        ({"text": "It is getting worse.", "points": [], "sources": [1]}, "No point below supports this"),
        ({"text": "It is getting worse.", "points": [9], "sources": [1]}, "No point below supports this"),
        ({"text": "It lasted 3 days.", "points": [1], "sources": [1]}, "Not in the points below: 3"),
    ],
)
def test_sentence_without_support_in_the_points_is_flagged(brief, fake_llm, sentence, problem):
    fake_llm.sentences.append(sentence)
    result = brief(entry("a", title="Offline for 3 days"))
    assert len(summary_calls(fake_llm)) == 2
    assert [s.problems for s in result.executive_summary] == [[], [problem]]


def test_worse_second_summary_is_not_used(brief, fake_llm):
    fake_llm.brief = TWO_POINTS
    fake_llm.second_summary = {"title": "", "sentences": []}
    assert brief(entry("a")).executive_summary[0].text == "One portal failed."


def test_sentence_without_sources_takes_those_of_its_points(brief, fake_llm):
    fake_llm.sentences = [{"text": "One portal failed.", "points": [1]}]
    assert brief(entry("a")).executive_summary[0] == BriefPoint(text="One portal failed.", cites=[1])


def test_summary_can_add_the_points_it_needs(brief, fake_llm):
    """The summary is not cut down to the points there are; points are added to support it."""
    fake_llm.brief = {
        "what_happened": [{"text": "A portal failed.", "sources": [1]}, {"text": "A bank failed.", "sources": [2]}],
    }
    fake_llm.sentences = [
        {"text": "A portal failed for 3 days.", "points": [1, 3], "sources": [1]},
        {"text": "A bank failed.", "points": [2], "sources": [2]},
        {"text": "Costs are unknown.", "points": [4], "sources": [1]},
    ]
    fake_llm.added_points = [
        {"section": "what_happened", "text": "It lasted 3 days.", "sources": [1]},
        {"section": "gaps", "text": "Nobody gives the cost.", "sources": []},
    ]
    first = entry("a", title="Offline for 3 days", published_on=date(2026, 1, 1))
    result = brief(first, entry("b", published_on=date(2026, 2, 1)))
    assert len(summary_calls(fake_llm)) == 1 and [s.problems for s in result.executive_summary] == [[], [], []]
    # An added point follows the others about the same source.
    assert [p.text for p in result.sections["what_happened"]] == ["A portal failed.", "It lasted 3 days.", "A bank failed."]
    assert [p.text for p in result.sections["gaps"]] == ["Nobody gives the cost."]


def test_added_points_are_checked_like_the_others(brief, fake_llm):
    fake_llm.sentences = [{"text": "One portal failed.", "points": [1, 2, 3], "sources": [1]}]
    fake_llm.added_points = [
        {"section": "no such section", "text": "It hit 7,000 people.", "sources": [1]},
        {"section": "patterns", "text": " ", "sources": []},
    ]
    result = brief(entry("a"))
    added = result.sections["what_happened"][1]
    assert added.text == "It hit 7,000 people." and "7,000" in added.problems[0] and result.sections["patterns"] == []


def test_blank_added_point_supports_nothing(brief, fake_llm):
    fake_llm.sentences.append({"text": "It got worse.", "points": [2], "sources": [1]})
    fake_llm.added_points = [{"section": "patterns", "text": " ", "sources": []}]
    assert brief(entry("a")).executive_summary[1].problems == ["No point below supports this"]


def test_correction_asks_for_a_point_rather_than_a_shorter_summary(brief, fake_llm):
    fake_llm.sentences.append({"text": "It lasted 3 days.", "points": [], "sources": [1]})
    brief(entry("a"))
    assert "add a point" in summary_calls(fake_llm)[1]


def test_reports_and_guidance_have_their_own_section(brief, fake_llm):
    fake_llm.brief = {"reports_and_guidance": [{"text": "A yearly report counts more scams.", "sources": [1]}]}
    result = brief(entry("a", kind="report"))
    assert [p.text for p in result.sections["reports_and_guidance"]] == ["A yearly report counts more scams."]
    assert 'section="reports_and_guidance"' in summary_calls(fake_llm)[0]
    assert "- reports_and_guidance:" in prompts.brief_draft() and "reports and guidance" in prompts.brief_summary()
