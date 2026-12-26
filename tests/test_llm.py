import json

import httpx
import pytest
from pydantic import BaseModel

from cybernews.llm import BadModelOutput, OllamaLLM, OllamaUnavailable, embedding_models, text_models

TAGS = [
    {"name": "gemma4:12b-mlx", "size": 7, "capabilities": ["completion", "vision"], "details": {}},
    {
        "name": "gemma4:cloud",
        "size": 1,
        "capabilities": ["completion"],
        "remote_host": "https://ollama.com",
        "details": {"context_length": 262144},
    },
    {"name": "embeddinggemma-2:latest", "size": 1, "capabilities": ["embedding"], "details": {}},
    {"name": "x/z-image-turbo:latest", "size": 1, "capabilities": ["image"], "details": {}},
    {"name": "phonon:en", "size": 1, "capabilities": ["speech"], "details": {}},
    {"name": "glm-ocr:latest", "size": 1, "capabilities": ["completion", "vision"], "details": {}},
    {"name": "llama-guard3:8b", "size": 1, "capabilities": ["completion"], "details": {}},
]


class Small(BaseModel):
    overview: str


class FakeOllama:
    def __init__(self):
        self.replies, self.requests, self.tags = [], [], TAGS
        self.error = "sign in first"

    @property
    def calls(self):
        return len(self.requests)

    def __call__(self, request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": self.tags})
        body = json.loads(request.content)
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion"], "model_info": {"gemma4.context_length": 4096}})
        self.requests.append(body)
        if request.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[1.0, 0.0] for _ in body["input"]]})
        reply = self.replies.pop(0)
        if isinstance(reply, int):
            return httpx.Response(reply, json={"error": self.error})
        return httpx.Response(200, json={"message": {"content": reply}})

    def llm(self):
        return OllamaLLM(transport=httpx.MockTransport(self))


@pytest.fixture
def fake_ollama():
    return FakeOllama()


@pytest.fixture
def models(fake_ollama):
    return fake_ollama.llm().list_models()


def call_small_schema(fake):
    return fake.llm().chat_json("gemma4:12b-mlx", "Be exact.", "Summarize.", Small, 8192)


def test_only_text_models_are_offered(models):
    assert [m.name for m in text_models(models)] == ["gemma4:12b-mlx", "gemma4:cloud"]
    assert "glm-ocr:latest" in [m.name for m in text_models(models, show_all=True)]
    assert "phonon:en" not in [m.name for m in text_models(models, show_all=True)]


def test_cloud_label(models):
    local, cloud = models[0], models[1]
    assert "cloud: article text leaves this computer" in cloud.label
    assert local.label == "gemma4:12b-mlx"


def test_context_length_comes_from_the_model(models):
    assert models[0].context_length == 4096
    assert models[1].context_length == 262144


def test_older_ollama_without_capabilities_or_remote_host(fake_ollama):
    fake_ollama.tags = [{"name": "gpt-oss:20b-cloud", "size": 1, "details": {}}]
    [model] = fake_ollama.llm().list_models()
    assert model.is_cloud and model.capabilities == ["completion"]


def test_schema_goes_in_both_format_and_prompt(fake_ollama):
    fake_ollama.replies = ['{"overview": "ok"}']
    call_small_schema(fake_ollama)
    [request] = fake_ollama.requests
    assert request["format"] == Small.model_json_schema()
    assert "overview" in request["messages"][0]["content"]
    assert request["options"]["num_ctx"] == 8192


def test_prose_reply_is_retried_once(fake_ollama):
    fake_ollama.replies = ["**Incident Record**", '{"overview": "ok"}']
    assert call_small_schema(fake_ollama).overview == "ok"
    assert fake_ollama.calls == 2


@pytest.mark.parametrize("reply", ['```json\n{"overview": "ok"}\n```', 'Here it is:\n{"overview": "ok"}\nDone.'])
def test_json_wrapped_in_other_text_is_accepted(fake_ollama, reply):
    fake_ollama.replies = [reply]
    assert call_small_schema(fake_ollama).overview == "ok"


def test_two_prose_replies_fail(fake_ollama):
    fake_ollama.replies = ["no", "still no"]
    with pytest.raises(BadModelOutput):
        call_small_schema(fake_ollama)


def test_model_error_is_explained(fake_ollama):
    fake_ollama.replies = [401]
    with pytest.raises(BadModelOutput, match="sign in first"):
        call_small_schema(fake_ollama)


def test_ollama_not_running():
    def refuse(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(OllamaUnavailable):
        OllamaLLM(transport=httpx.MockTransport(refuse)).list_models()


class Optional(BaseModel):
    items: list[Small] = []
    note: str | None = None


def test_every_field_is_required_so_models_do_not_skip_any(fake_ollama):
    fake_ollama.replies = ['{"items": [], "note": null}']
    fake_ollama.llm().chat_json("m", "s", "u", Optional, 8192)
    assert fake_ollama.requests[0]["format"]["required"] == ["items", "note"]


def test_text_that_is_too_long_is_reported_not_cut(fake_ollama):
    from cybernews.llm import PromptTooLong

    fake_ollama.replies = [400]
    fake_ollama.error = "request (17208 tokens) exceeds the available context size (4096 tokens), try increasing it"
    with pytest.raises(PromptTooLong):
        call_small_schema(fake_ollama)
    assert fake_ollama.requests[0]["truncate"] is False


def test_local_ollama_is_not_sent_through_a_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.com:8080")
    assert OllamaLLM()._http.trust_env is False


def test_reply_length_is_capped_so_a_stuck_model_stops(fake_ollama):
    fake_ollama.replies = ['{"overview": "ok"}'] * 2
    fake_ollama.llm().chat_json("m", "s", "u", Small, 32768)
    assert fake_ollama.requests[0]["options"]["num_predict"] == 6000
    fake_ollama.llm().chat_json("m", "s", "u", Small, 4096)
    assert fake_ollama.requests[1]["options"]["num_predict"] == 2048


def test_embedding_models_are_listed_separately(fake_ollama):
    models = fake_ollama.llm().list_models()
    assert [m.name for m in embedding_models(models)] == ["embeddinggemma-2:latest"]


@pytest.mark.parametrize(
    "model,purpose,sent",
    [
        ("embeddinggemma-2:latest", "query", "task: search result | query: x"),
        ("embeddinggemma-2:latest", "document", "title: none | text: x"),
        ("nomic-embed-text", "document", "search_document: x"),
        ("mxbai-embed-large:latest", "query", "Represent this sentence for searching relevant passages: x"),
        ("mxbai-embed-large:latest", "document", "x"),
        ("someone/unknown-embed", "query", "x"),
    ],
)
def test_text_is_sent_the_way_each_embedding_model_expects(fake_ollama, model, purpose, sent):
    assert fake_ollama.llm().embed(model, ["x"], purpose) == [[1.0, 0.0]]
    assert fake_ollama.requests[0] == {"model": model, "input": [sent], "truncate": True}
