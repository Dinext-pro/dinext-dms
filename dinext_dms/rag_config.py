"""Connection to the site operator's Yandex Cloud AI Studio folder."""

import os
import re
from contextlib import contextmanager
from dataclasses import dataclass

import frappe
from frappe import _
from frappe.utils import cint
from document_management.frappe_document_management.rag import providers

ENDPOINT = "https://ai.api.cloud.yandex.net/v1"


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


def configured():
    folder = frappe.conf.get("dinext_dms_yandex_folder_id") or ""
    enabled = frappe.conf.get("dinext_dms_yandex_ai_enabled", 0)
    return bool(cint(enabled) and isinstance(folder, str) and re.fullmatch(r"[a-z0-9-]{1,63}", folder)
                and _credential())


def get_config():
    if not configured():
        frappe.throw(_("Configure Yandex Cloud AI Studio for document search and chat."))
    return Config(frappe.conf.dinext_dms_yandex_folder_id)


@contextmanager
def _client(config):
    import httpx
    from openai import APIError, OpenAI

    credential = _credential()
    if not credential:
        frappe.throw(_("Configure Yandex Cloud AI Studio for document search and chat."))
    with OpenAI(
        api_key=credential, project=config.folder, base_url=ENDPOINT, max_retries=0,
        default_headers={"x-data-logging-enabled": "false"}, timeout=config.timeout,
        http_client=httpx.Client(trust_env=False, follow_redirects=False, timeout=config.timeout),
    ) as client:
        try:
            yield client
        except APIError:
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
        return "".join(providers.stream_with_client(client, config.chat_model, messages))
