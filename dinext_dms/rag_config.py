"""OpenAI-compatible connections for Dinext document search, chat and tagging."""

import json
import re
import shutil
import socket
from contextlib import contextmanager
from dataclasses import dataclass, field
from ipaddress import ip_address
from urllib.parse import urlsplit

import frappe
from document_management.frappe_document_management.rag import providers
from frappe import _
from frappe.utils import cint, flt

from dinext_dms.constants import SETTINGS

COMPATIBLE_PROVIDER = "OpenAI Compatible"
API_KEY_FIELD = "openai_compatible_api_key"
OPTIONS_FIELD = "custom_dinext_ai_options"
ENDPOINT_FIELDS = ("chat_endpoint", "embedding_endpoint")
OPTIONS_KEYS = {"query_embedding_model", "chat_headers", "embedding_headers", "chat_json_mode"}
HEADER_NAME = re.compile(r"[!#$%&'*+.\-^_`|~0-9A-Za-z]+")
RESERVED_HEADERS = {
    "accept", "accept-encoding", "connection", "content-encoding", "content-length",
    "content-type", "expect", "forwarded", "host", "location", "origin", "referer",
    "te", "trailer", "transfer-encoding", "upgrade",
}
SECRET_HEADER = re.compile(r"auth|cookie|credential|password|secret|signature|token|(?:^|[-_])key(?:$|[-_])", re.I)
BASE_PATH = re.compile(r"(?:/[-_.~A-Za-z0-9]+)*/?")
DNS_NAME = re.compile(r"(?=.{1,253}\Z)[a-zA-Z0-9-]{1,63}(?:\.[a-zA-Z0-9-]{1,63})*")


@dataclass(frozen=True, kw_only=True)
class Config:
    endpoint: str = ""
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    api_key: str = field(default="", repr=False)
    allow_internal: bool = False
    chunk_size: int = 140
    chunk_overlap: int = 25
    context_size: int = 8192
    top_k: int = 6
    min_semantic_score: float = 0.25
    rate_limit: int = 10
    timeout: int = 60


@dataclass(frozen=True, kw_only=True)
class ChatConfig(Config):
    chat_model: str
    json_mode: str = "schema"


@dataclass(frozen=True, kw_only=True)
class EmbeddingConfig(Config):
    document_model: str
    query_model: str


def _parse_headers(raw):
    if not isinstance(raw, dict):
        raise ValueError(_("AI connection headers must be a JSON object with string values."))
    headers = {}
    for name, value in raw.items():
        normalized = name.lower()
        if (not HEADER_NAME.fullmatch(name) or len(name) > 128 or normalized in headers
                or normalized in RESERVED_HEADERS or normalized.startswith(("proxy-", "x-forwarded-"))
                or SECRET_HEADER.search(normalized)):
            raise ValueError(_("Use only non-secret AI connection headers. Put the key in OpenAI Compatible API Key."))
        if not isinstance(value, str) or len(value) > 1024 or not re.fullmatch(r"[ -~]*", value):
            raise ValueError(_("AI connection header values must be single-line ASCII text."))
        headers[normalized] = value.strip()
    return tuple(sorted(headers.items()))


def _options(settings):
    try:
        raw = json.loads(settings.get(OPTIONS_FIELD) or "{}")
    except (RecursionError, TypeError, ValueError):
        raise ValueError(_("Enter a JSON object in Dinext AI Connection Options.")) from None
    if not isinstance(raw, dict) or raw.keys() - OPTIONS_KEYS:
        raise ValueError(_("Use query_embedding_model, chat_headers, embedding_headers and chat_json_mode in Dinext AI Connection Options."))
    query_model = raw.get("query_embedding_model", "")
    json_mode = raw.get("chat_json_mode", "schema")
    if not isinstance(query_model, str):
        raise ValueError(_("The query embedding model must be a string."))
    if json_mode not in ("schema", "text"):
        raise ValueError(_("Set chat_json_mode to schema or text."))
    return {
        "query_embedding_model": query_model.strip(),
        "chat_headers": _parse_headers(raw.get("chat_headers", {})),
        "embedding_headers": _parse_headers(raw.get("embedding_headers", {})),
        "chat_json_mode": json_mode,
    }


def _endpoint(raw, allow_internal):
    error = _("Enter an HTTPS AI base URL without credentials, a query string or a fragment.")
    if not isinstance(raw, str) or not raw.isascii() or re.search(r"[\x00-\x20\x7f\\?#]", raw):
        raise ValueError(error)
    try:
        parsed = urlsplit(raw)
        hostname = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if (not hostname or parsed.username is not None or parsed.password is not None
            or not BASE_PATH.fullmatch(parsed.path) or {".", ".."}.intersection(parsed.path.split("/"))
            or parsed.netloc.endswith(":") or port == 0
            or parsed.scheme not in {"http", "https"}):
        raise ValueError(error)
    try:
        address = ip_address(hostname)
    except ValueError:
        if not DNS_NAME.fullmatch(hostname) or any(label.startswith("-") or label.endswith("-")
                                                   for label in hostname.split(".")):
            raise ValueError(error) from None
        address = None
    is_loopback = hostname == "localhost" or (address is not None and address.is_loopback)
    if address is not None and (address.is_link_local or address.is_unspecified or address.is_multicast):
        raise ValueError(_("AI endpoints cannot use link-local, unspecified or multicast addresses."))
    if parsed.scheme == "http" and not (allow_internal and is_loopback):
        raise ValueError(error)
    if not allow_internal and (is_loopback or (address is not None and not address.is_global)):
        raise ValueError(_("Enable Allow Internal AI Endpoints to use a private or local AI endpoint."))
    return parsed._replace(netloc=parsed.netloc.lower(), path=parsed.path.rstrip("/")).geturl()


def _settings_values(settings):
    chunk_size = max(100, cint(settings.get("rag_chunk_size"), default=Config.chunk_size))
    score = settings.get("rag_min_semantic_score")
    return {
        "chunk_size": chunk_size,
        "chunk_overlap": min(chunk_size - 1, max(0, cint(settings.get("rag_chunk_overlap"), default=Config.chunk_overlap))),
        "context_size": max(1024, cint(settings.get("rag_context_size"), default=Config.context_size)),
        "top_k": min(20, max(1, cint(settings.get("rag_top_k"), default=Config.top_k))),
        "min_semantic_score": Config.min_semantic_score if score in (None, "") else flt(score),
        "rate_limit": max(1, cint(settings.get("chat_rate_limit_per_minute"), default=Config.rate_limit)),
        "timeout": max(10, cint(settings.get("rag_timeout"), default=Config.timeout)),
    }


def _connection(settings, kind, options):
    if settings.get(f"{kind}_provider") != COMPATIBLE_PROVIDER:
        raise ValueError(_("Select OpenAI Compatible for this Dinext AI connection."))
    raw = (settings.get(f"{kind}_endpoint") or "").strip()
    if not raw:
        raise ValueError(_("Enter the base URL of this Dinext AI connection."))
    allow_internal = bool(cint(settings.get("allow_internal_ai_endpoints")))
    endpoint = _endpoint(raw, allow_internal)
    api_key = settings.get_password(API_KEY_FIELD, raise_exception=False) if settings.get(API_KEY_FIELD) else ""
    if not api_key or not api_key.strip():
        raise ValueError(_("Enter the OpenAI Compatible API Key for Dinext AI."))
    return {
        "endpoint": endpoint, "headers": options[f"{kind}_headers"],
        "api_key": api_key.strip(), "allow_internal": allow_internal, **_settings_values(settings),
    }


def _read_chat(settings):
    options = _options(settings)
    values = _connection(settings, "chat", options)
    model = (settings.get("rag_model") or "").strip()
    if not model:
        raise ValueError(_("Enter the chat model for Dinext AI."))
    return ChatConfig(chat_model=model, json_mode=options["chat_json_mode"], **values)


def _read_embedding(settings):
    if not cint(settings.get("enable_semantic_search")):
        raise ValueError(_("Dinext semantic search is disabled."))
    options = _options(settings)
    values = _connection(settings, "embedding", options)
    model = (settings.get("embedding_model") or "").strip()
    if not model:
        raise ValueError(_("Enter the document embedding model for Dinext AI."))
    return EmbeddingConfig(document_model=model, query_model=options["query_embedding_model"] or model, **values)


def validate_settings(settings, method=None):
    try:
        if settings.has_value_changed(OPTIONS_FIELD):
            _options(settings)
        allow_internal = bool(cint(settings.get("allow_internal_ai_endpoints")))
        for name in ENDPOINT_FIELDS:
            kind = name.removesuffix("_endpoint")
            if (settings.get(f"{kind}_provider") == COMPATIBLE_PROVIDER
                    and (settings.has_value_changed(name) or settings.has_value_changed(f"{kind}_provider")
                         or settings.has_value_changed("allow_internal_ai_endpoints"))
                    and (endpoint := (settings.get(name) or "").strip())):
                _endpoint(endpoint, allow_internal)
    except ValueError as error:
        frappe.throw(str(error))


def _configured(read, settings=None):
    try:
        return read(settings if settings is not None else frappe.get_cached_doc(SETTINGS))
    except ValueError:
        return None


def rebuild_after_settings_change(settings, method=None):
    from dinext_dms.semantic import _signature, queue_rebuild

    current = _configured(_read_embedding, settings)
    if current is None:
        return
    before = settings.get_doc_before_save()
    previous = _configured(_read_embedding, before) if before else None
    if previous is None or _signature(previous) != _signature(current):
        queue_rebuild()


def configured():
    return _configured(_read_embedding) is not None


def chat_configured():
    return _configured(_read_chat) is not None


def get_config():
    config = _configured(_read_embedding)
    if not config:
        frappe.throw(_("Configure the Dinext embedding connection in Document Management Settings."))
    return config


def get_chat_config():
    config = _configured(_read_chat)
    if not config:
        frappe.throw(_("Configure the Dinext chat connection in Document Management Settings."))
    return config


def _connection_error():
    return _("The configured AI service could not complete the request.")


def _endpoint_unavailable():
    return _("The configured AI endpoint is inaccessible or disallowed.")


def _authorized_peer(config):
    """Resolve the endpoint once and return an address permitted for the connection."""
    endpoint = urlsplit(config.endpoint)
    port = endpoint.port or (443 if endpoint.scheme == "https" else 80)
    error = _endpoint_unavailable()
    try:
        addresses = tuple(dict.fromkeys(
            ip_address(info[4][0]) for info in socket.getaddrinfo(endpoint.hostname, port, type=socket.SOCK_STREAM)
        ))
    except (OSError, ValueError):
        raise ValueError(error) from None
    if not addresses:
        raise ValueError(error)
    for address in addresses:
        ip = getattr(address, "ipv4_mapped", None) or address
        if (
            ip.is_link_local or ip.is_unspecified or ip.is_multicast
            or (not config.allow_internal and (not ip.is_global or ip.is_reserved))
            or (endpoint.scheme == "http" and not ip.is_loopback)
        ):
            raise ValueError(error)
    return str(addresses[0])


@contextmanager
def _client(config):
    from openai import APIError, DefaultHttpxClient, OpenAI

    class ConfiguredClient(OpenAI):
        @property
        def default_headers(self):
            # The SDK can read ambient OpenAI headers. Send only the site's values.
            return {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {config.api_key}",
                **dict(config.headers),
            }

    try:
        peer = _authorized_peer(config)
    except ValueError as error:
        raise RuntimeError(str(error)) from None

    def connect_to_peer(request):
        # Connect to the checked address, keeping the original Host header and TLS server name.
        request.extensions["sni_hostname"] = request.url.host
        request.url = request.url.copy_with(host=peer)

    with DefaultHttpxClient(
        trust_env=False, follow_redirects=False, timeout=config.timeout, event_hooks={"request": [connect_to_peer]},
    ) as transport:
        with ConfiguredClient(api_key=config.api_key, organization="", project="", base_url=config.endpoint, max_retries=0,
                    timeout=config.timeout, http_client=transport) as client:
            try:
                yield client
            except APIError:
                raise RuntimeError(_connection_error()) from None


def embed(texts, config, *, query=False, before_send=None):
    with _client(config) as client:
        model = config.query_model if query else config.document_model
        vectors = []
        for text in texts:
            if before_send:
                before_send()
            response = client.embeddings.create(input=" ".join(text.split()), encoding_format="float", model=model)
            if not response.data or not response.data[0].embedding:
                raise RuntimeError(_connection_error())
            vectors.append(response.data[0].embedding)
    return providers.normalize_embeddings(vectors)


def complete(messages, config, *, before_send=None):
    with _client(config) as client:
        if before_send:
            before_send()
        with client.chat.completions.create(model=config.chat_model, messages=messages, stream=True) as events:
            answer = "".join(event.choices[0].delta.content or "" for event in events if event.choices)
    if not answer.strip():
        raise RuntimeError(_connection_error())
    return answer


def complete_json(messages, config, *, schema, max_tokens, before_send=None):
    options = {}
    if config.json_mode == "schema":
        options["response_format"] = {"type": "json_schema", "json_schema": schema}
    else:
        messages = [
            {"role": "system", "content": (
                "Return only a JSON object that matches this schema. Do not wrap it in Markdown. "
                + json.dumps(schema["schema"])
            )},
            *messages,
        ]
    with _client(config) as client:
        if before_send:
            before_send()
        response = client.chat.completions.create(
            model=config.chat_model, messages=messages, stream=False, temperature=0, max_tokens=max_tokens, **options,
        )
    if not response.choices or response.choices[0].finish_reason != "stop":
        raise RuntimeError(_connection_error())
    try:
        return json.loads(response.choices[0].message.content or "")
    except ValueError:
        raise RuntimeError(_connection_error()) from None


@frappe.whitelist()
def check_system_health() -> dict:
    """Supply Dinext status to the Document Management System Health dialog."""
    from document_management.frappe_document_management.doctype.document_management_settings.document_management_settings import (
        _check_folder_ingestion_health,
    )
    from document_management.search import tantivy_backend

    from dinext_dms.semantic import index_status

    frappe.only_for("System Manager")
    settings = frappe.get_cached_doc(SETTINGS)
    endpoints = {}
    embedding = None
    for kind, read in (("chat", _read_chat), ("embedding", _read_embedding)):
        info = {"provider": settings.get(f"{kind}_provider") or COMPATIBLE_PROVIDER, "ok": False}
        try:
            config = read(settings)
        except ValueError as error:
            info["detail"] = str(error)
        else:
            if kind == "embedding":
                embedding = config
            try:
                _authorized_peer(config)
                info.update(ok=True, endpoint=config.endpoint)
            except ValueError:
                info["detail"] = _endpoint_unavailable()
        endpoints[kind] = info
    return {
        "binaries": {name: bool(shutil.which(name)) for name in ("ocrmypdf", "tesseract", "libreoffice", "pdftoppm")},
        "tantivy_ready": tantivy_backend.index_exists(),
        "rag_index": index_status(embedding),
        "endpoints": endpoints,
        "folder_ingestion": _check_folder_ingestion_health(settings),
        "encryption_enabled": bool(cint(settings.get("enable_file_encryption"))),
    }
