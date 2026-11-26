"""Use Document Management Settings with the OpenAI-compatible API of Yandex AI Studio."""

import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import frappe
import httpx
import jwt
from frappe import _
from frappe.utils import cint, flt, get_datetime
from document_management.frappe_document_management.rag import providers

from dinext_dms.constants import SETTINGS

ENDPOINT = "https://ai.api.cloud.yandex.net/v1"
IAM_ENDPOINT = "https://iam.api.cloud.yandex.net/iam/v1/tokens"
COMPATIBLE_PROVIDER = "OpenAI Compatible"
API_KEY_FIELD = "openai_compatible_api_key"
KEY_FILE_FIELD = "custom_dinext_yandex_key_file"
PROXY_FIELD = "custom_dinext_yandex_https_proxy"
CONNECTION_FIELDS = (
    "enable_semantic_search",
    "chat_provider",
    "embedding_provider",
    "chat_endpoint",
    "embedding_endpoint",
    "rag_model",
    "embedding_model",
    API_KEY_FIELD,
    KEY_FILE_FIELD,
    PROXY_FIELD,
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
    proxy: str | None = field(default=None, repr=False)
    key_file: Path | None = field(default=None, repr=False)


def _password(settings, fieldname):
    return settings.get_password(fieldname, raise_exception=False) if settings.get(fieldname) else None


def _proxy_url(settings):
    value = (_password(settings, PROXY_FIELD) or "").strip()
    if not value:
        return None
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        url = None
    if not url or url.scheme not in ("http", "https") or not url.host or url.raw_path != b"/" or url.fragment:
        raise ValueError(_("Enter an HTTP or HTTPS proxy URL for Yandex AI Studio."))
    return value


def _authorized_key_file(settings):
    path = Path((settings.get(KEY_FILE_FIELD) or "").strip())
    try:
        if path.is_absolute() and path.is_file() and os.access(path, os.R_OK):
            return path
    except OSError:
        pass
    raise ValueError(_("Enter a Yandex API key or an accessible authorized key file."))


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

    api_key = (
        (_password(settings, API_KEY_FIELD) or "").strip()
        or os.environ.get("YANDEX_API_KEY")
        or os.environ.get("YANDEX_IAM_TOKEN")
    )
    key_file = None if api_key else _authorized_key_file(settings)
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
        api_key=api_key, key_file=key_file, proxy=_proxy_url(settings),
    )


def validate_settings(settings, method=None):
    if any(settings.has_value_changed(name) for name in CONNECTION_FIELDS):
        try:
            _read_settings(settings)
        except ValueError as error:
            frappe.throw(str(error))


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


class YandexIamError(RuntimeError):
    pass


@dataclass(frozen=True)
class _IamToken:
    value: str = field(repr=False)
    expires_at: datetime
    key_modified: int


_iam_tokens: dict[tuple[Path, str | None], _IamToken] = {}


def _service_account_token(config, transport):
    try:
        now = datetime.now(timezone.utc)
        modified = config.key_file.stat().st_mtime_ns
        cache_key = (config.key_file, config.proxy)
        cached = _iam_tokens.get(cache_key)
        if cached and cached.key_modified == modified and cached.expires_at > now + timedelta(minutes=5):
            return cached.value

        key = json.loads(config.key_file.read_bytes())
        issued = int(now.timestamp())
        assertion = jwt.encode(
            {"iss": key["service_account_id"], "aud": IAM_ENDPOINT, "iat": issued, "exp": issued + 300},
            key["private_key"], algorithm="PS256", headers={"kid": key["id"]},
        )
        response = transport.post(IAM_ENDPOINT, json={"jwt": assertion})
        response.raise_for_status()
        result = response.json()
        token, expires_at = result["iamToken"], get_datetime(result["expiresAt"])
        if not isinstance(token, str) or not token or expires_at <= now:
            raise ValueError
        _iam_tokens[cache_key] = _IamToken(token, expires_at, modified)
        return token
    except (OSError, KeyError, TypeError, ValueError, jwt.PyJWTError, httpx.HTTPError):
        raise YandexIamError(_("Yandex Cloud AI Studio could not complete the request.")) from None


@contextmanager
def _client(config):
    from openai import APIError, OpenAI

    credential = config.api_key
    if not credential and not config.key_file:
        frappe.throw(_("Configure Yandex Cloud AI Studio for document search and chat."))
    try:
        transport = httpx.Client(
            proxy=config.proxy, trust_env=False, follow_redirects=False, timeout=config.timeout,
        )
    except ValueError:
        frappe.throw(_("Configure Yandex Cloud AI Studio for document search and chat."))
    with transport:
        credential = credential or _service_account_token(config, transport)
        try:
            with OpenAI(
                api_key=credential, project=config.folder, base_url=ENDPOINT, max_retries=0,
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
