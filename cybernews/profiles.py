"""Using the same models and checks for a subject other than cybersecurity."""

from pydantic import Field

from . import prompts
from .llm import LLM, find_models
from .models import Profile, Tidy
from .pipeline import limits


class InSubject:
    """A language model that gets every instruction in the wording for one subject."""

    def __init__(self, llm: LLM, profile: Profile):
        self._llm, self._profile = llm, profile

    def list_models(self):
        return self._llm.list_models()

    def chat_json(self, model, system, user, schema, num_ctx):
        return self._llm.chat_json(model, prompts.for_subject(system, self._profile), user, schema, num_ctx)

    def embed(self, model, texts, purpose):
        return self._llm.embed(model, texts, purpose)


def for_collection(llm: LLM, profile: Profile | None) -> LLM:
    """A collection without a profile is about cybersecurity, which the instructions are written for."""
    return InSubject(llm, profile) if profile else llm


class SuggestedTopic(Tidy):
    name: str = ""
    description: str = ""


class SuggestedTopics(Tidy):
    topics: list[SuggestedTopic] = Field(default_factory=list)


def suggest_topics(llm: LLM, model: str, subject: str) -> dict[str, str]:
    """Topics to start a collection with, and what each covers."""
    num_ctx, _ = limits(find_models(llm, [model])[model])
    reply = llm.chat_json(model, prompts.SUGGEST_TOPICS, f"Subject: {subject}", SuggestedTopics, num_ctx)
    return unique_topics([(t.name, t.description) for t in reply.topics])


def unique_topics(topics: list[tuple[str, str]]) -> dict[str, str]:
    """Without empty names and names that differ only in capitals."""
    found: dict[str, tuple[str, str]] = {}
    for name, description in topics:
        if name := " ".join(name.split()):
            found.setdefault(name.casefold(), (name, " ".join(description.split())))
    return dict(found.values())
