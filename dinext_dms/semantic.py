"""Semantic retrieval over private, exact revisions of Dinext documents."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

import frappe
import numpy as np
from frappe import _
from frappe.utils import cint
from document_management.frappe_document_management.rag.chunking import chunk_pages

from dinext_dms import catalog, constants as c
from dinext_dms.access import document_allowed, revision_allowed
from dinext_dms.document_fields import can_read_ocr
from dinext_dms.identity import fingerprint
from dinext_dms.rag_config import configured, embed, get_config
from dinext_dms.revisions import is_published_revision, revision_text
from dinext_dms.search_models import SearchReference, SemanticSearchFormInput, SemanticSearchItem, SemanticSearchResponse
from dinext_dms.storage import version_content


def parse_filters(raw):
    source = frappe.parse_json(raw) if raw else {}
    if not isinstance(source, dict):
        frappe.throw(_("Invalid document filters."))
    filters = {"related_records": catalog.parse_related_records(source)}
    if category := source.get("category"):
        if not isinstance(category, str) or len(category) > 140:
            frappe.throw(_("Invalid document filters."))
        filters["category"] = category
    for key in ("categories", "tags"):
        if source.get(key):
            values = source[key]
            if not isinstance(values, list) or len(values) > 100 or any(
                not isinstance(value, str) or len(value) > 140 for value in values
            ):
                frappe.throw(_("Invalid document filters."))
            filters[key] = values
    scope = source.get("scope", "effective")
    if not isinstance(scope, str) or scope not in catalog.SCOPES:
        frappe.throw(_("Unknown document filter."))
    filters["scope"] = scope
    if "processing_errors" in source:
        if not isinstance(source["processing_errors"], bool):
            frappe.throw(_("Invalid document filters."))
        filters["processing_errors"] = source["processing_errors"]
    if source.get("my_approvals"):
        filters["my_approvals"] = True
    folder_mode = source.get("folder_mode", False)
    folder = source.get("folder", "")
    if not isinstance(folder_mode, bool) or not isinstance(folder, str) or len(folder) > 140:
        frappe.throw(_("Invalid document filters."))
    if folder_mode:
        filters.update(folder_mode=True, folder=folder)
    return filters


def folder_scope(filters, *, remember=False):
    """Resolve the selected File at read time. None means an unrestricted location."""
    if not filters or not filters.get("folder_mode") or not filters.get("folder"):
        return None
    from dinext_dms.folder_catalog import FolderBrowser

    browser = FolderBrowser({**filters, "query": True})
    row = browser.tree.visible.get(browser.folder)
    if not row:
        return set()
    identity = str(row.creation)
    if remember:
        filters.setdefault("folder_creation", identity)
    if filters.get("folder_creation", identity) != identity:
        return set()
    return browser.physical_scope()


def _index():
    directory = Path(frappe.get_site_path("private", "dinext_dms_semantic"))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(directory / "vectors.sqlite3", timeout=15)
    db.execute("""CREATE TABLE IF NOT EXISTS chunks (
        site TEXT NOT NULL, document TEXT NOT NULL, revision TEXT NOT NULL, sha TEXT NOT NULL,
        signature TEXT NOT NULL, position INTEGER NOT NULL, page INTEGER NOT NULL,
        content TEXT NOT NULL, vector BLOB NOT NULL,
        PRIMARY KEY (site, document, revision, sha, signature, position))""")
    return db


def _signature(config):
    return json.dumps([config.document_model, config.query_model,
                       config.chunk_size, config.chunk_overlap])


def _text_snapshot(record, extracted):
    return fingerprint([record.title, revision_text(record, extracted)])


def binding(document, revision, *, effective, physical_folders=None):
    """Resolve the current OCR projection and apply exact revision access."""
    try:
        parent = frappe.get_doc(c.DOCUMENT, document)
        record = frappe.get_doc(c.REVISION, revision)
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        return None
    if (parent.is_deleted or parent.get(c.OWNER_FIELD) != c.PROVIDER or record.document != document
            or (physical_folders is not None and (record.get("folder") or "") not in physical_folders)
            or (effective and not _is_effective(parent, record))
            or not can_read_ocr()
            or not document_allowed(parent, frappe.session.user)
            or not revision_allowed(record, frappe.session.user, parent=parent)):
        return None
    version = frappe.db.get_value(
        c.VERSION, {"name": record.source_version_id, "document": document},
        ["file_checksum", "original_id", "ocr_content"], as_dict=True,
    )
    if (not version or not record.original_sha256 or version.file_checksum != record.original_sha256
            or version.original_id != record.original_file):
        return None
    return {
        "document": document, "revision": revision, "sha": record.original_sha256,
        "effective": effective, "title": record.title, "version": record.revision_number,
        "text_snapshot": _text_snapshot(record, version.ocr_content),
        "ocr_corrected": "ocr_content" in (frappe.parse_json(record.current_field_values) or {}),
    }


def _is_effective(parent, record):
    return parent.get(c.EFFECTIVE) == record.name and bool(record.sealed_at) and is_published_revision(record)


def readable(source, physical_folders=None):
    current = binding(source["document"], source["revision"], effective=source["effective"], physical_folders=physical_folders)
    if not current or current["sha"] != source["sha"]:
        return False
    if "text_snapshot" in source:
        return current["text_snapshot"] == source["text_snapshot"]
    return not current["ocr_corrected"]


def _refresh_reads():
    # Called only in read-only retrieval stages. Observe concurrent commits and evict request-local ACL caches.
    if getattr(frappe.local, "job", None) or getattr(frappe.local, "request", None):
        frappe.db.rollback()
        frappe.local.cache.clear()
        frappe.local.role_permissions = {}
        frappe.local.user_perms = None


def _require_sources(sources, filters=None):
    _refresh_reads()
    physical = folder_scope(filters)
    if physical == set() or not all(readable(src, physical) for src in sources):
        frappe.throw(_("Document revision is unavailable."), frappe.PermissionError)


def _chunk_rows(record, extracted, config):
    text = revision_text(record, extracted)
    chunks = (chunk_pages(text.split("\f"), config.chunk_size, config.chunk_overlap)
              or chunk_pages([record.title], config.chunk_size, config.chunk_overlap))
    return [(chunk.chunk_index, chunk.page_number if "\f" in text else 0, chunk.content) for chunk in chunks]


def _encode(record, config, source, exact=None, *, filters=None):
    exact = exact or version_content(record.document, record.source_version_id)
    if (exact["checksum"] != source["sha"]
            or _text_snapshot(record, exact["text"]) != source["text_snapshot"]):
        return []
    rows = _chunk_rows(record, exact["text"], config)
    if not rows:
        return []
    vectors = embed([content for _, _, content in rows], config, before_send=lambda: _require_sources([source], filters))
    return [row + (vector.tobytes(),) for row, vector in zip(rows, vectors, strict=True)]


def index_revision(revision_name):
    """Background worker. Never enroll working, historical or trashed content."""
    if not configured():
        return False
    record = frappe.get_doc(c.REVISION, revision_name)
    parent = frappe.get_doc(c.DOCUMENT, record.document)
    if parent.is_deleted or parent.get(c.OWNER_FIELD) != c.PROVIDER or not _is_effective(parent, record):
        return False
    config = get_config()
    source = binding(parent.name, record.name, effective=True)
    if not source:
        return False
    original = version_content(record.document, record.source_version_id)
    rows = _encode(record, config, source, original)
    # Access can be revoked while the last remote embedding request is in flight.
    _refresh_reads()
    if not rows or not readable(source):
        return False
    # Confirm the OCR snapshot also matches: the same revision may finish OCR mid-job.
    # Current locking read also serializes concurrent publication and OCR index jobs.
    parent = frappe.get_doc(c.DOCUMENT, record.document, for_update=True)
    record = frappe.get_doc(c.REVISION, record.name, for_update=True)
    if parent.is_deleted or not _is_effective(parent, record) or parent.get(c.OWNER_FIELD) != c.PROVIDER:
        return False
    version = frappe.db.get_value(c.VERSION, {"name": record.source_version_id, "document": record.document},
                                  ["original_id", "file_checksum", "ocr_content"], as_dict=True, for_update=True)
    if (not version or version.original_id != record.original_file or version.file_checksum != record.original_sha256
            or _text_snapshot(record, version.ocr_content) != source["text_snapshot"]):
        return False
    signature = _signature(config) + ":" + source["text_snapshot"]
    key = (frappe.local.site, record.document, record.name, record.original_sha256, signature)
    with closing(_index()) as db, db:
        db.execute("DELETE FROM chunks WHERE site=? AND document=? AND revision=? AND sha=? AND signature=?", key)
        db.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?)", [key + row for row in rows])
    return True


def enqueue_revision(revision_name):
    if revision_name and configured():
        frappe.enqueue("dinext_dms.semantic.index_revision", revision_name=revision_name,
                       queue="long", timeout=1800, enqueue_after_commit=True)


def queue_rebuild():
    frappe.enqueue("dinext_dms.semantic.rebuild_index", queue="long", timeout=1800, enqueue_after_commit=True)


@frappe.whitelist(methods=["POST"])
def enqueue_rebuild_index() -> None:
    """Queue the managed document index rebuild from Desk."""
    frappe.only_for("System Manager")
    get_config()
    queue_rebuild()


def rebuild_index():
    """Queue one indexing job per effective managed document."""
    get_config()
    revisions = frappe.get_all(c.DOCUMENT, filters={c.OWNER_FIELD: c.PROVIDER, "is_deleted": 0,
                                c.EFFECTIVE: ["is", "set"]}, pluck=c.EFFECTIVE)
    for revision in revisions:
        enqueue_revision(revision)
    return len(revisions)


def _eligible(filters):
    selected = {key: value for key, value in filters.items() if key not in {"folder", "folder_mode", "folder_creation"}}
    physical = folder_scope(filters)
    start = scan_start = 0
    while True:
        result = catalog.list_documents(**selected, physical_folders=physical, start=start, scan_start=scan_start)
        for item in result["items"]:
            current = binding(item["document"], item["name"], effective=True)
            if current:
                yield current
        start = result["next"]
        if start is None:
            return
        scan_start = result.get("next_scan", 0)


def _stored_rows(db, source, config):
    signature = _signature(config)
    key = (frappe.local.site, source["document"], source["revision"], source["sha"])
    select = ("SELECT position,page,content,vector FROM chunks "
              "WHERE site=? AND document=? AND revision=? AND sha=? AND signature=? ORDER BY position")
    found = False
    for row in db.execute(select, (*key, signature + ":" + source["text_snapshot"])):
        found = True
        yield row
    if found or source["ocr_corrected"]:
        return

    # Legacy indexes lack an OCR digest. Reuse their vectors only if every chunk
    # still matches this exact revision, including its position and page number.
    legacy = db.execute(select, (*key, signature)).fetchall()
    if legacy:
        record = frappe.get_doc(c.REVISION, source["revision"])
        exact = version_content(record.document, record.source_version_id)
        if (exact["checksum"] == source["sha"]
                and _text_snapshot(record, exact["text"]) == source["text_snapshot"]
                and [row[:3] for row in legacy] == _chunk_rows(record, exact["text"], config)):
            yield from legacy


def _rows(sources, config, filters=None):
    with closing(_index()) as db:
        for source in sources:
            if source["effective"]:
                entries = _stored_rows(db, source, config)
            else:
                # A pinned working or historical version lives in this request only.
                entries = _encode(frappe.get_doc(c.REVISION, source["revision"]), config, source, filters=filters)
            for _, page, content, vector in entries:
                yield source, page, content, np.frombuffer(vector, dtype="float32")


def retrieve(query, filters, *, pinned=None, limit=20, distinct=False, question_sources=()):
    config = get_config()
    if pinned:
        if not readable(pinned, folder_scope(filters)):
            return []
        sources = [pinned]
    else:
        sources = _eligible(filters)
    query_vector = None
    scored = []
    for source, page, content, vector in _rows(sources, config, filters):
        if query_vector is None:
            query_vector = embed([query], config, query=True,
                                 before_send=lambda: _require_sources(question_sources, filters))[0]
        score = float(np.dot(vector, query_vector))
        if score >= config.min_semantic_score:
            scored.append({**source, "page": page, "content": content, "score": score})
    scored.sort(key=lambda row: row["score"], reverse=True)
    selected = []
    seen = set()
    if not scored:
        return []
    _refresh_reads()
    physical = folder_scope(filters)
    for row in scored:
        if distinct and row["revision"] in seen:
            continue
        if readable(row, physical):
            selected.append(row)
            seen.add(row["revision"])
        if len(selected) == limit:
            break
    return selected


def reference(chunk) -> SearchReference:
    return {key: chunk[key] for key in ("document", "revision", "title", "version", "page", "score")} | {
        "url": "/app/dinext-document-revision/" + quote(chunk["revision"], safe=""),
        "excerpt": chunk["content"][:360],
    }


@frappe.whitelist(methods=["GET", "POST"])
def search(query: str, filters=None, limit=20) -> SemanticSearchResponse:
    """Find relevant excerpts in readable published revisions."""
    form_input: SemanticSearchFormInput = {"query": query, "filters": filters, "limit": limit}
    query = (form_input["query"] or "").strip()
    if not query or len(query) > 4000:
        frappe.throw(_("Enter a search query of up to 4000 characters."))
    maximum = max(1, min(cint(form_input.get("limit")), 100))
    filters = parse_filters(form_input.get("filters"))
    if not configured():
        return {"results": [], "status": "unconfigured"}
    if folder_scope(filters, remember=True) == set():
        return {"results": [], "status": "ready"}
    chunks = retrieve(query, filters, limit=maximum, distinct=True)
    if chunks:
        _refresh_reads()
    results: dict[str, SemanticSearchItem] = {}
    physical = folder_scope(filters)
    for chunk in chunks:
        if not readable(chunk, physical):
            continue
        ref = reference(chunk)
        results.setdefault(chunk["revision"], {**ref, "snippet": ref["excerpt"]})
        if len(results) >= maximum:
            break
    return {"results": list(results.values()), "status": "ready"}
