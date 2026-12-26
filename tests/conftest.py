from datetime import date, datetime, timezone

import pytest

from cybernews.models import Draft, Entry, Extraction, KeyFact, Summary

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def make_extraction(**changes) -> Extraction:
    values = dict(
        title="Example State portal outage",
        kind="news",
        publisher="Example News",
        published_on=date(2026, 12, 20),
        organizations=["Example State"],
        sectors=["education"],
        attack_types=["ransomware"],
        audience=["college"],
        topics=["Ransomware"],
        summary=Summary(
            overview="A college portal went offline.",
            key_facts=[KeyFact(statement="The portal was offline.", passage="the portal was offline")],
            lessons=["Keep offline backups."],
        ),
    )
    values.update(changes)
    return Extraction(**values)


def make_entry(id="2026-12-25-a1b2c3d4", **changes) -> Entry:
    values = dict(
        id=id,
        created_at=NOW,
        updated_at=NOW,
        retrieved_at=NOW,
        kind="news",
        title="Example State portal outage",
        url="https://example.com/a",
        canonical_url="https://example.com/a",
        publisher="Example News",
        published_on=date(2026, 12, 20),
        origin="pasted link",
        sectors=["education"],
        attack_types=["ransomware"],
        summary=make_extraction().summary,
        drafts=[Draft(model="m1", is_cloud=False, created_at=NOW, status="ok", output=make_extraction())],
        primary_model="m1",
    )
    values.update(changes)
    return Entry(**values)


@pytest.fixture
def sample_entry():
    return make_entry()


@pytest.fixture
def store(tmp_path):
    from cybernews.store import Store

    folder = tmp_path / "shared"
    folder.mkdir()
    return Store.create(folder, "News")
