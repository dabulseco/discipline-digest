from datetime import date

import pytest

from cybernews.incidents import candidates, dismiss, file_entry, join, split
from tests.conftest import make_entry


def entry(letter, **changes):
    changes.setdefault("title", letter.upper())
    return make_entry(f"2026-12-25-{letter * 8}", canonical_url=letter, **changes)


@pytest.fixture
def add(store):
    def add(letter, **changes):
        e = entry(letter, **changes)
        store.save_new(e, "text")
        return e

    return add


@pytest.fixture
def check(store, fake_llm, settings):
    return lambda e, related=(): file_entry(store.load(e.id), store, fake_llm, settings, list(related))


def incident(store, e):
    id = store.load(e.id).incident_id
    return store.resolved_incidents()[id] if id else None


def test_candidates_need_a_reason_and_a_close_date():
    elsewhere = {"organizations": ["Elsewhere"]}
    new = entry("a", published_on=date(2026, 12, 20))
    same_org = entry("b", published_on=date(2026, 12, 1), organizations=["EXAMPLE state"])
    too_old = entry("c", published_on=date(2026, 9, 1))
    unknown_date = entry("d", published_on=None)
    similar, unrelated = entry("e", **elsewhere), entry("f", **elsewhere)
    standard, deleted = entry("0", kind="standard"), entry("1", deleted=True)
    everything = [new, same_org, too_old, unknown_date, similar, unrelated, standard, deleted]
    assert {e.id for e in candidates(new, everything, [similar.id])} == {same_org.id, unknown_date.id, similar.id}


def test_at_most_five_candidates_and_the_likeliest_first():
    others = [entry(c) for c in "bcdef0"]
    found = candidates(entry("a"), others, [others[-1].id])
    assert len(found) == 5 and found[0] == others[-1]


def test_same_event_is_grouped_under_the_earlier_title(store, add, check, fake_llm):
    old, new = add("a", published_on=date(2026, 12, 1)), add("b")
    fake_llm.same_event = {"A": "yes"}
    check(new)
    assert incident(store, old).name == "A" and incident(store, old) == incident(store, new)


def test_third_report_joins_the_same_event(store, add, check, fake_llm):
    a, b, c = add("a"), add("b"), add("c")
    join(store, a.id, b.id)
    fake_llm.same_event = {"A": "yes"}
    check(c)
    assert incident(store, a) == incident(store, b) == incident(store, c) and len(store.incidents()) == 1


def test_unsure_is_only_suggested(store, add, check, fake_llm):
    a, b = add("a"), add("b")
    fake_llm.same_event = {"A": "unsure"}
    check(b)
    assert incident(store, a) is incident(store, b) is None
    assert store.load(b.id).incident_suggestions == [a.id]


def test_no_changes_nothing(store, add, check):
    add("a"), (b := add("b"))
    check(b)
    assert store.load(b.id) == b and store.incidents() == []


def test_yes_to_two_different_events_is_only_suggested(store, add, check, fake_llm):
    a, b, c, d, new = (add(x) for x in "abcde")
    join(store, a.id, b.id), join(store, c.id, d.id)
    fake_llm.same_event = {"A": "yes", "C": "yes"}
    check(new)
    assert incident(store, new) is None
    assert set(store.load(new.id).incident_suggestions) == {a.id, c.id}


def test_dismissed_pair_is_never_asked_about_again(store, add, check, fake_llm):
    a, b = add("a"), add("b")
    fake_llm.same_event = {"A": "unsure"}
    check(b)
    dismiss(store, a.id, b.id)
    a, b = store.load(a.id), store.load(b.id)
    assert (a.not_same_event, b.not_same_event, b.incident_suggestions) == ([b.id], [a.id], [])
    assert candidates(a, [b], [b.id]) == candidates(b, [a], [a.id]) == []


def test_entry_that_was_split_off_is_left_alone(store, add, check, fake_llm):
    a, b, c = add("a"), add("b"), add("c")
    join(store, a.id, b.id)
    split(store, b.id)
    assert incident(store, b) is None and store.load(b.id).edited_fields == ["incident_id"]
    fake_llm.same_event = {x: "yes" for x in "ABC"}
    check(b), check(c)
    assert incident(store, b) is None and incident(store, c) == incident(store, a)
    join(store, a.id, b.id)  # by hand it still can be
    assert incident(store, b) == incident(store, a) and store.load(b.id).edited_fields == []


def test_joining_two_events_keeps_one(store, add):
    a, b, c, d = (add(x) for x in "abcd")
    join(store, a.id, b.id), join(store, c.id, d.id)
    join(store, d.id, a.id)
    assert len({incident(store, e).id for e in (a, b, c, d)}) == 1
    assert sorted(i.status for i in store.incidents()) == ["active", "merged"]


def test_only_news_is_grouped_automatically(store, add, check, fake_llm):
    add("a"), (b := add("b", kind="report"))
    fake_llm.same_event = {"A": "yes"}
    check(b)
    assert fake_llm.calls == [] and incident(store, b) is None


@pytest.mark.parametrize("victim", [None, "", "Unknown", "an unnamed college", "not named"])
def test_same_event_needs_a_named_victim(store, add, check, fake_llm, victim):
    a, b = add("a"), add("b")
    fake_llm.same_event, fake_llm.victim = {"A": "yes"}, victim
    check(b)
    assert incident(store, b) is None and store.load(b.id).incident_suggestions == [a.id]


def meanwhile(fake_llm, action):
    """Something a person does while the model is thinking."""
    original = fake_llm.chat_json

    def chat_json(*args):
        action()
        return original(*args)

    fake_llm.chat_json = chat_json


def test_events_joined_by_a_person_meanwhile_are_not_merged(store, add, check, fake_llm):
    a, b, c, d = (add(x) for x in "abcd")
    join(store, a.id, b.id)
    fake_llm.same_event = {"A": "yes"}
    meanwhile(fake_llm, lambda: join(store, d.id, c.id))
    check(d)
    assert incident(store, d) == incident(store, c) != incident(store, a)


def test_decision_made_meanwhile_is_kept(store, add, check, fake_llm):
    a, b = add("a"), add("b")
    fake_llm.same_event = {"A": "yes"}
    meanwhile(fake_llm, lambda: dismiss(store, a.id, b.id))
    check(b)
    assert incident(store, a) is incident(store, b) is None and store.load(b.id).not_same_event == [a.id]


def test_entry_split_off_meanwhile_is_left_alone(store, add, check, fake_llm):
    a, b, c = add("a"), add("b"), add("c")
    join(store, a.id, b.id)
    fake_llm.same_event = {"A": "yes"}
    meanwhile(fake_llm, lambda: split(store, a.id))
    check(c)
    assert incident(store, a) is None


def test_only_possible_entries_count_towards_the_closest(store):
    from cybernews.incidents import possible

    entry = make_entry("2026-12-25-aaaaaaaa")
    far = make_entry("2026-12-25-bbbbbbbb", published_on=date(2020, 1, 1))
    near = make_entry("2026-12-25-cccccccc", organizations=[])
    assert [e.id for e in possible(entry, [entry, far, near])] == [near.id]
