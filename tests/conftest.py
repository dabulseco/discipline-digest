import re
from datetime import date, datetime, timezone

import pytest

from cybernews.models import Brief, BriefPoint, BriefSource, Draft, Entry, Extraction, KeyFact, Summary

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


def make_request(entry_ids, **changes):
    from cybernews.models import BriefRequest, new_id

    id = new_id()
    values = dict(id=id, series_id=id, title="Attacks on schools", question="attacks on schools", entry_ids=entry_ids)
    return BriefRequest(**{**values, **changes})


def make_brief(**changes):
    source = BriefSource(
        number=1, entry_id="2026-12-25-a1b2c3d4", event=1, title="An outage", kind="news", publisher="Example News",
        published_on=None, url="https://example.com/a", overview="O", facts=[],
    )  # fmt: skip
    values = dict(
        created_at=NOW,
        sections={
            "what_happened": [BriefPoint(text="A portal failed.", cites=[1, 4])],
            "patterns": [],
            "gaps": [BriefPoint(text="Costs.", problems=["No source cited"])],
        },
        sources=[source],
        draft_models=["m1"],
        failed_models=[],
        primary_model="m1",
        read_in_groups=False,
    )
    return Brief(**{**make_request(["2026-12-25-a1b2c3d4"]).model_dump(), **values, **changes})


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
        organizations=["Example State"],
        audience=["college"],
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


class FakeLLM:
    """Answers like Ollama would, and records what it was sent."""

    def __init__(self, names=("m1", "m2", "m3")):
        from cybernews.llm import ModelInfo

        self.models = [
            ModelInfo(name=n, is_cloud=n.endswith("cloud"), capabilities=["completion"], size=1, context_length=16384)
            for n in names
        ]
        self.models += [
            ModelInfo(name=n, is_cloud=n.endswith("cloud"), capabilities=["embedding"], size=1) for n in ("e1", "e2:cloud")
        ]
        self.embed_fails = False
        self.embedded: list[tuple[str, str]] = []
        self.failing: set[str] = set()
        self.merge_fails = False
        self.running = True
        self.calls: list[tuple[str, str, str]] = []
        self.final = make_extraction()
        self.max_chars: int | None = None
        self.same_event: dict[str, str] = {}  # what to answer about an entry with this title
        self.event_check_fails = False
        self.victim: str | None = "Example State"
        self.brief = {"what_happened": [{"text": "A portal went offline.", "sources": [1]}]}

        self.brief_title = "Portal outage disrupts a college"
        self.sentences = [{"text": "One portal failed.", "points": [1], "sources": [1]}]
        self.added_points: list[dict] = []
        self.second_summary: dict | None = None  # the answer after being told about problems
        self.summary_fails = False

    def list_models(self):
        from cybernews.llm import OllamaUnavailable

        if not self.running:
            raise OllamaUnavailable("Ollama is not responding.")
        return self.models

    def chat_json(self, model, system, user, schema, num_ctx):
        from cybernews import prompts
        from cybernews.llm import BadModelOutput, PromptTooLong

        self.list_models()
        if self.max_chars and len(user) > self.max_chars:
            raise PromptTooLong("too long")
        self.calls.append((model, system, user))
        if system.startswith(prompts.BRIEF):
            if model in self.failing or (self.merge_fails and prompts.BRIEF_MERGE in system):
                raise BadModelOutput(f"{model} failed")
            if prompts.BRIEF_SUMMARY in system:
                if self.summary_fails:
                    raise BadModelOutput("summary failed")
                if prompts.SUMMARY_PROBLEMS in user and self.second_summary:
                    return schema.model_validate(self.second_summary)
                return schema.model_validate(
                    {"title": self.brief_title, "sentences": self.sentences, "added_points": self.added_points}
                )
            return schema.model_validate(self.brief)
        if system.startswith(prompts.SAME_EVENT):
            if self.event_check_fails:
                raise BadModelOutput("check failed")
            titles = re.findall(r'<report number="(\d+)">\nTitle: (.*)', user)
            answers = [{"number": n, "victim": self.victim, "same_event": self.same_event.get(t, "no")} for n, t in titles]
            return schema.model_validate({"answers": [*answers, {"number": 99, "victim": "X", "same_event": "yes"}]})
        if system.startswith(prompts.MERGE):
            if self.merge_fails:
                raise BadModelOutput("merge failed")
            return self.final.model_copy(deep=True)
        if model in self.failing:
            raise BadModelOutput(f"{model} failed")
        return make_extraction()

    def embed(self, model, texts, purpose):
        """Texts are alike if they mention the same subjects."""
        from cybernews.llm import BadModelOutput

        self.list_models()
        if self.embed_fails:
            raise BadModelOutput("embedding failed")
        self.embedded += [(model, t) for t in texts]
        subjects = (("school", "college", "education"), ("skimmer", "card"), ("phish", "scam"))
        return [[0.1, *(float(any(w in t.lower() for w in s)) for s in subjects)] for t in texts]

    def fail(self, *names):
        self.failing |= set(names)

    def text_sent_to(self, model):
        return "\n".join(user for m, _, user in self.calls if m == model)


@pytest.fixture
def fake_llm():
    return FakeLLM()


@pytest.fixture
def settings():
    from cybernews.settings import Settings

    return Settings(draft_models=["m1", "m2", "m3"], primary_model="m1")


@pytest.fixture(autouse=True)
def own_app_folder(tmp_path, monkeypatch):
    """No test may touch the files of the installed app."""
    monkeypatch.setenv("CYBERNEWS_HOME", str(tmp_path / "app"))
