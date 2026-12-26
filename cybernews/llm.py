"""Talking to Ollama on this machine."""

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Literal, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

DEFAULT_HOST = "http://localhost:11434"
CLOUD_LABEL = "cloud: article text leaves this computer"
MAX_REPLY_TOKENS = 6000  # about three times a full record; stops a model that repeats itself
NARROW_PURPOSE = ("ocr", "guard", "embed")

Purpose = Literal["document", "query"]
# How each family of embedding models expects text, from its model card:
# https://ai.google.dev/gemma/docs/embeddinggemma/model_card, https://ollama.com/library/mxbai-embed-large
# and https://huggingface.co/nomic-ai/nomic-embed-text-v1.5
PREFIXES: dict[str, dict[Purpose, str]] = {
    "embeddinggemma": {"query": "task: search result | query: ", "document": "title: none | text: "},
    "mxbai-embed-large": {"query": "Represent this sentence for searching relevant passages: ", "document": ""},
    "nomic-embed-text": {"query": "search_query: ", "document": "search_document: "},
}


class OllamaUnavailable(Exception):
    """Ollama is not running or cannot be reached."""


class ModelMissing(Exception):
    """A chosen model is no longer installed."""

    def __init__(self, name: str):
        super().__init__(f"{name} is not installed in Ollama. Choose a replacement in Settings.")


class BadModelOutput(Exception):
    """A model failed, or did not return the requested form."""


class PromptTooLong(BadModelOutput):
    """The text does not fit in what the model can read at once."""


class ModelInfo(BaseModel):
    name: str
    is_cloud: bool
    capabilities: list[str]
    size: int
    context_length: int | None = None

    @property
    def label(self) -> str:
        return f"{self.name} ({CLOUD_LABEL})" if self.is_cloud else self.name


class LLM(Protocol):
    def list_models(self) -> list[ModelInfo]: ...

    def chat_json(self, model: str, system: str, user: str, schema: type[T], num_ctx: int) -> T: ...

    def embed(self, model: str, texts: list[str], purpose: Purpose) -> list[list[float]]: ...


def text_models(models: list[ModelInfo], show_all: bool = False) -> list[ModelInfo]:
    return [
        m
        for m in models
        if "completion" in m.capabilities and (show_all or not any(w in m.name.lower() for w in NARROW_PURPOSE))
    ]


def find_models(llm: LLM, names: list[str]) -> dict[str, ModelInfo]:
    models = {m.name: m for m in llm.list_models()}
    if missing := [n for n in names if n not in models]:
        raise ModelMissing(missing[0])
    return models


def embedding_models(models: list[ModelInfo]) -> list[ModelInfo]:
    return [m for m in models if "embedding" in m.capabilities]


class OllamaLLM:
    def __init__(self, host: str = DEFAULT_HOST, transport: httpx.BaseTransport | None = None):
        # Ollama is on this computer, so any network proxy is skipped.
        # Long documents on a slow machine can take many minutes per reply.
        timeout = httpx.Timeout(1800, connect=5)
        self._http = httpx.Client(base_url=host, timeout=timeout, transport=transport, trust_env=False)

    def list_models(self) -> list[ModelInfo]:
        tags = self._request("GET", "/api/tags").get("models", [])
        with ThreadPoolExecutor(max_workers=8) as pool:
            return list(pool.map(self._describe, tags))

    def chat_json(self, model: str, system: str, user: str, schema: type[T], num_ctx: int) -> T:
        form = _all_required(schema.model_json_schema())
        messages = [
            {
                "role": "system",
                "content": f"{system}\n\nReply with only one JSON object that follows this JSON schema:\n{json.dumps(form)}",
            },
            {"role": "user", "content": user},
        ]
        error = ""
        for _ in range(2):
            reply = self._request(
                "POST",
                "/api/chat",
                {
                    "model": model,
                    "messages": messages,
                    "stream": False,
                    # Report text that is too long instead of silently dropping some of it.
                    "truncate": False,
                    "think": False,
                    # Some cloud models ignore this, so the schema is in the prompt too.
                    "format": form,
                    "options": {
                        "temperature": 0,
                        "num_ctx": num_ctx,
                        "num_predict": min(MAX_REPLY_TOKENS, num_ctx // 2),
                    },
                },
            )
            content = reply.get("message", {}).get("content", "")
            try:
                return schema.model_validate_json(_json_part(content))
            except ValidationError as e:
                error = "; ".join(f"{'.'.join(map(str, i['loc']))}: {i['msg']}" for i in e.errors()[:5])
            messages = messages[:2] + [
                {"role": "assistant", "content": content[:2000]},
                {"role": "user", "content": f"That was not valid ({error}). Reply again with only the JSON object."},
            ]
        raise BadModelOutput(f"{model} did not return the requested form: {error}")

    def embed(self, model: str, texts: list[str], purpose: Purpose) -> list[list[float]]:
        prefix = next((p[purpose] for family, p in PREFIXES.items() if model.split("/")[-1].startswith(family)), "")
        # Someone is waiting for a query, and Ollama may be busy with a long summary.
        seconds = 15 if purpose == "query" else 300
        body = {"model": model, "input": [prefix + t for t in texts], "truncate": True}
        vectors = self._request("POST", "/api/embed", body, seconds).get("embeddings") or []
        if len(vectors) != len(texts):
            raise BadModelOutput(f"{model} did not return a result for every text.")
        return vectors

    def _describe(self, tag: dict) -> ModelInfo:
        capabilities = tag.get("capabilities")
        context = (tag.get("details") or {}).get("context_length")
        if capabilities is None or context is None:
            try:
                shown = self._request("POST", "/api/show", {"model": tag["name"]})
            except BadModelOutput:
                shown = {}
            capabilities = capabilities if capabilities is not None else shown.get("capabilities") or []
            info = shown.get("model_info") or {}
            context = context or next((v for k, v in info.items() if k.endswith(".context_length")), None)
        name = tag["name"]
        return ModelInfo(
            name=name,
            is_cloud=bool(tag.get("remote_host")) or name.split(":")[-1].endswith("cloud"),
            capabilities=capabilities,
            size=tag.get("size", 0),
            context_length=context,
        )

    def _request(self, method: str, path: str, body: dict | None = None, seconds: float | None = None) -> dict:
        timeout = httpx.Timeout(seconds, connect=5) if seconds else httpx.USE_CLIENT_DEFAULT
        try:
            response = self._http.request(method, path, json=body, timeout=timeout)
        except httpx.ReadTimeout as e:
            raise BadModelOutput("The model took too long to reply.") from e
        except httpx.HTTPError as e:
            raise OllamaUnavailable("Ollama is not responding. Open the Ollama app, then try again.") from e
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.is_error:
            error = str(data.get("error") or response.status_code)
            too_long = "exceed" in error and "context" in error
            raise (PromptTooLong if too_long else BadModelOutput)(f"Ollama reported an error: {error}")
        return data


def _json_part(content: str) -> str:
    start, end = content.find("{"), content.rfind("}")
    return content[start : end + 1] if 0 <= start < end else content


def _all_required(form):
    """Mark every field as required, so that a model must answer each one."""
    if isinstance(form, dict):
        form = {k: _all_required(v) for k, v in form.items()}
        if form.get("type") == "object" and "properties" in form:
            form["required"] = list(form["properties"])
    elif isinstance(form, list):
        form = [_all_required(v) for v in form]
    return form
