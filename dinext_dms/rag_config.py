"""Connection to the site operator's Yandex Cloud AI Studio folder."""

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
from frappe.utils import cint, get_datetime
from document_management.frappe_document_management.rag import providers

ENDPOINT = "https://ai.api.cloud.yandex.net/v1"
IAM_ENDPOINT = "https://iam.api.cloud.yandex.net/iam/v1/tokens"


@dataclass(frozen=True)
class Config:
    folder: str
    chunk_size: int = 140
    chunk_overlap: int = 25
    context_size: int = 8192
    top_k: int = 6
    min_semantic_score: float = 0.25
    rate_limit: int = 10
    timeout: int = 60
    proxy: str | None = field(default=None, repr=False)
    key_file: Path | None = None

    @property
    def document_model(self):
        return f"emb://{self.folder}/text-search-doc/latest"

    @property
    def query_model(self):
        return f"emb://{self.folder}/text-search-query/latest"

    @property
    def chat_model(self):
        return f"gpt://{self.folder}/yandexgpt-5.1"


def _credential():
    return os.environ.get("YANDEX_API_KEY") or os.environ.get("YANDEX_IAM_TOKEN")


def _site_config():
    folder = frappe.conf.get("dinext_dms_yandex_folder_id") or ""
    enabled = frappe.conf.get("dinext_dms_yandex_ai_enabled", 0)
    if not (cint(enabled) and isinstance(folder, str) and re.fullmatch(r"[a-z0-9-]{1,63}", folder)):
        return None
    path = frappe.conf.get("dinext_dms_yandex_service_account_key_file")
    key_file = Path(path) if isinstance(path, str) and os.path.isabs(path) else None
    if not _credential():
        try:
            if not key_file or not key_file.is_file():
                return None
        except OSError:
            return None
    return Config(folder, key_file=key_file, proxy=frappe.conf.get("dinext_dms_yandex_https_proxy") or None)


def configured():
    return _site_config() is not None


def get_config():
    config = _site_config()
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

    credential = _credential()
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
