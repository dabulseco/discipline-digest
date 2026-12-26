import pytest

from cybernews.edits import apply_edits, differences
from cybernews.models import KeyFact


def test_only_real_changes_are_marked_as_edited(sample_entry):
    changes = {"title": "Better title", "kind": sample_entry.kind, "summary.lessons": ["New"]}
    edited = apply_edits(sample_entry, changes)
    assert edited.title == "Better title" and edited.summary.lessons == ["New"]
    assert edited.edited_fields == ["title", "summary.lessons"]
    assert sample_entry.title != "Better title" and sample_entry.summary.lessons != ["New"]


def test_notes_are_not_marked_as_edited(sample_entry):
    edited = apply_edits(sample_entry, {"user_notes": "Use in unit 3"})
    assert edited.user_notes == "Use in unit 3" and edited.edited_fields == []


def test_editing_twice_marks_a_field_once(sample_entry):
    edited = apply_edits(apply_edits(sample_entry, {"title": "A"}), {"title": "B"})
    assert edited.edited_fields == ["title"]


def test_other_fields_cannot_be_edited(sample_entry):
    with pytest.raises(ValueError):
        apply_edits(sample_entry, {"drafts": []})


def test_facts_can_be_edited(sample_entry):
    fact = KeyFact(statement="Clearer", passage="the portal was offline", page=2, passage_found=True)
    edited = apply_edits(sample_entry, {"summary.key_facts": [fact]})
    assert edited.summary.key_facts == [fact] and edited.edited_fields == ["summary.key_facts"]


def test_differences_lists_only_editable_fields(sample_entry):
    other = apply_edits(sample_entry, {"title": "Other", "summary.overview": "Changed"})
    other = other.model_copy(update={"revision": 9, "incident_id": "i1"})
    assert differences(sample_entry, other) == [
        ("title", sample_entry.title, "Other"),
        ("summary.overview", sample_entry.summary.overview, "Changed"),
    ]
