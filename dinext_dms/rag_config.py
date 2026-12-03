"""Use Document Management Settings with the OpenAI-compatible API of Yandex AI Studio."""

import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field

import frappe
import httpx
from document_management.frappe_document_management.rag import providers
from frappe import _
from frappe.utils import cint, flt

from dinext_dms.constants import SETTINGS

ENDPOINT = "https://ai.api.cloud.yandex.net/v1"
COMPATIBLE_PROVIDER = "OpenAI Compatible"
API_KEY_FIELD = "openai_compatible_api_key"
CONNECTION_FIELDS = (
    "enable_semantic_search",
    "chat_provider",
    "embedding_provider",
    "chat_endpoint",
    "embedding_endpoint",
    "rag_model",
    "embedding_model",
    API_KEY_FIELD,
)

CHAT_URI = re.compile(r"gpt://([a-z0-9-]{1,63})/[a-zA-Z0-9._-]+(?:/[a-zA-Z0-9._-]*)?")
DOCUMENT_URI = re.compile(
    r"emb://([a-z0-9-]{1,63})/(text-search|text-embeddings-v2)-doc(/[a-zA-Z0-9._-]*)?"
)


@dataclass(frozen=True)
class Config:
    folder: str
    chat_model: str
    document_model: str
    query_model: str
    chunk_size: int = 140
    chunk_overlap: int = 25
    context_size: int = 8192
    top_k: int = 6
    min_semantic_score: float = 0.25
    rate_limit: int = 10
    timeout: int = 60
    api_key: str | None = field(default=None, repr=False)


def _read_settings(settings):
    if not cint(settings.get("enable_semantic_search")):
        return None
    if settings.chat_provider != COMPATIBLE_PROVIDER or settings.embedding_provider != COMPATIBLE_PROVIDER:
        raise ValueError(_("Select OpenAI Compatible for both Yandex AI Studio providers."))
    if any((settings.get(name) or "").strip().rstrip("/") != ENDPOINT
           for name in ("chat_endpoint", "embedding_endpoint")):
        raise ValueError(_("Set both Yandex AI Studio endpoints to {0}.").format(ENDPOINT))

    chat_model = (settings.get("rag_model") or "").strip()
    document_model = (settings.get("embedding_model") or "").strip()
    chat = CHAT_URI.fullmatch(chat_model)
    document = DOCUMENT_URI.fullmatch(document_model)
    if not chat or not document or chat[1] != document[1]:
        raise ValueError(_("Enter Yandex chat and document embedding model URIs from the same cloud folder."))
    folder, family, version = document.groups()
    query_model = f"emb://{folder}/{family}-query{version or ''}"

    stored_key = settings.get_password(API_KEY_FIELD, raise_exception=False) if settings.get(API_KEY_FIELD) else None
    api_key = (
        (stored_key or "").strip()
        or os.environ.get("YANDEX_API_KEY")
        or os.environ.get("YANDEX_IAM_TOKEN")
    )
    if not api_key:
        raise ValueError(_("Enter a Yandex API key in Document Management Settings."))
    chunk_size = max(100, cint(settings.get("rag_chunk_size"), default=Config.chunk_size))
    score = settings.get("rag_min_semantic_score")
    return Config(
        folder, chat_model, document_model, query_model,
        chunk_size=chunk_size,
        chunk_overlap=min(chunk_size - 1, max(0, cint(settings.get("rag_chunk_overlap"), default=Config.chunk_overlap))),
        context_size=max(1024, cint(settings.get("rag_context_size"), default=Config.context_size)),
        top_k=min(20, max(1, cint(settings.get("rag_top_k"), default=Config.top_k))),
        min_semantic_score=Config.min_semantic_score if score in (None, "") else flt(score),
        rate_limit=max(1, cint(settings.get("chat_rate_limit_per_minute"), default=Config.rate_limit)),
        timeout=max(10, cint(settings.get("rag_timeout"), default=Config.timeout)),
        api_key=api_key,
    )


def validate_settings(settings, method=None):
    if any(settings.has_value_changed(name) for name in CONNECTION_FIELDS):
        try:
            _read_settings(settings)
        except ValueError as error:
            frappe.throw(str(error))


def rebuild_after_settings_change(settings, method=None):
    fields = ("enable_semantic_search", "embedding_model", "embedding_provider", "embedding_endpoint",
              "rag_chunk_size", "rag_chunk_overlap")
    if not any(settings.has_value_changed(name) for name in fields):
        return
    try:
        config = _read_settings(settings)
    except ValueError:
        return
    if config:
        from dinext_dms.semantic import queue_rebuild

        queue_rebuild()


def _settings_config():
    try:
        return _read_settings(frappe.get_cached_doc(SETTINGS))
    except ValueError:
        return None


def configured():
    return _settings_config() is not None


def get_config():
    config = _settings_config()
    if not config:
        frappe.throw(_("Configure Yandex Cloud AI Studio for document search and chat."))
    return config


@contextmanager
def _client(config):
    from openai import APIError, OpenAI

    if not config.api_key:
        frappe.throw(_("Configure Yandex Cloud AI Studio for document search and chat."))

    with httpx.Client(trust_env=False, follow_redirects=False, timeout=config.timeout) as transport:
        try:
            with OpenAI(
                api_key=config.api_key, project=config.folder, base_url=ENDPOINT, max_retries=0,
                default_headers={"x-data-logging-enabled": "false"}, timeout=config.timeout,
                http_client=transport,
            ) as client:
                yield client
        except (APIError, httpx.HTTPError):
            raise RuntimeError(_("Yandex Cloud AI Studio could not complete the request.")) from None


def embed(texts, config, *, query=False, before_send=None):
    with _client(config) as client:
        model = config.query_model if query else config.document_model
        vectors = []
        for text in texts:
            if before_send:
                before_send()
            response = client.embeddings.create(input=" ".join(text.split()), encoding_format="float", model=model)
            vectors.append(response.data[0].embedding)
    return providers.normalize_embeddings(vectors)


def complete(messages, config):
    with _client(config) as client:
        with client.chat.completions.create(model=config.chat_model, messages=messages, stream=True) as events:
            answer = "".join(event.choices[0].delta.content or "" for event in events if event.choices)
    if not answer.strip():
        raise RuntimeError(_("Yandex Cloud AI Studio could not complete the request."))
    return answer


def complete_json(messages, config, *, schema, max_tokens):
    with _client(config) as client:
        response = client.chat.completions.create(
            model=config.chat_model,
            messages=messages,
            stream=False,
            temperature=0,
            max_tokens=max_tokens,
            response_format={"type": "json_schema", "json_schema": schema},
        )
    if not response.choices or response.choices[0].finish_reason != "stop":
        raise RuntimeError(_("Yandex Cloud AI Studio could not complete the request."))
    return json.loads(response.choices[0].message.content or "")
