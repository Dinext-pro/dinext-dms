"""Private full-text index of the site's effective document revisions."""

from pathlib import Path

import frappe
from document_management.search.query import build_natural_query, fold_text
from filelock import FileLock

from dinext_dms import constants as c

INDEX_GENERATION = "1"
INDEX_FIELDS = {"title": 4.0, "title_normalized": 4.0, "content": 1.0, "content_normalized": 1.0}
IDENTITY_FIELDS = ("document", "revision", "original_sha256", "site", "generation")
REVISION_FIELDS = (
    "document",
    "title",
    "document_number",
    "source_version_id",
    "original_sha256",
    "sealed_at",
    "workflow_state",
)


def _index_path():
    return Path(frappe.get_site_path("private", "dinext_dms_search", f"gen-{INDEX_GENERATION}"))


def _schema():
    import tantivy

    schema = tantivy.SchemaBuilder()
    for field in IDENTITY_FIELDS:
        schema.add_text_field(field, stored=True, tokenizer_name="raw")
    for field in INDEX_FIELDS:
        schema.add_text_field(field)
    return schema.build()


def _record(revision, revision_name, text):
    import tantivy

    record = tantivy.Document()
    record.add_text("document", revision.document)
    record.add_text("revision", revision_name)
    record.add_text("original_sha256", revision.original_sha256)
    record.add_text("site", frappe.local.site)
    record.add_text("generation", INDEX_GENERATION)
    title = " ".join(filter(None, (revision.title, revision.document_number)))
    record.add_text("title", title)
    record.add_text("title_normalized", fold_text(title))
    record.add_text("content", text)
    record.add_text("content_normalized", fold_text(text))
    return record


def index_revision(revision_name):
    """Index a committed effective revision. Publication and OCR jobs share this path."""
    import tantivy

    revision = frappe.db.get_value(c.REVISION, revision_name, REVISION_FIELDS, as_dict=True)
    if not revision or not revision.sealed_at or revision.workflow_state not in {c.APPROVED, c.REGISTERED}:
        return False

    path = _index_path()
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    with FileLock(str(path / "index.lock"), timeout=5):
        # Serialize publication and index updates in Document -> technical Version order.
        # Use locking reads so an earlier transaction snapshot cannot resurrect an old pointer.
        parent = frappe.db.get_value(
            c.DOCUMENT,
            revision.document,
            [c.EFFECTIVE, "is_deleted", c.OWNER_FIELD],
            as_dict=True,
            for_update=True,
        )
        if (
            not parent or parent.get(c.OWNER_FIELD) != c.PROVIDER
            or parent.is_deleted or parent.get(c.EFFECTIVE) != revision_name
        ):
            return False
        original = frappe.db.get_value(
            c.VERSION,
            {"name": revision.source_version_id, "document": revision.document},
            ["file_checksum", "ocr_content"],
            as_dict=True,
            for_update=True,
        )
        if not original or not revision.original_sha256 or original.file_checksum != revision.original_sha256:
            return False
        index = (
            tantivy.Index.open(str(path))
            if tantivy.Index.exists(str(path))
            else tantivy.Index(_schema(), path=str(path))
        )
        writer = index.writer()
        writer.delete_documents_by_term("document", revision.document)
        writer.add_document(_record(revision, revision_name, original.ocr_content or ""))
        writer.commit()
        del writer
    return True


def index_processed_version(document, version_id):
    """Apply an OCR completion only if its exact version is currently effective."""
    revision_name = frappe.db.get_value(c.DOCUMENT, document, c.EFFECTIVE)
    if not revision_name:
        return False
    revision = frappe.db.get_value(c.REVISION, revision_name, REVISION_FIELDS, as_dict=True)
    if not revision or revision.document != document or revision.source_version_id != version_id:
        return False
    indexed = index_revision(revision_name)
    from dinext_dms.semantic import enqueue_revision

    enqueue_revision(revision_name)
    return indexed


def candidate_revisions(query):
    """Return internal candidate identities for live revision and permission checks."""
    import tantivy

    query = str(query or "").strip()[:180]
    if not query:
        return []
    path = _index_path()
    try:
        if not tantivy.Index.exists(str(path)):
            return []
        index = tantivy.Index.open(str(path))
        searcher = index.searcher()
        search_query = build_natural_query(index, query, INDEX_FIELDS, require_all=True)
        hits = searcher.search(search_query, limit=500, count=False).hits
    except (OSError, ValueError):
        return []

    result = []
    for _, address in hits:
        record = searcher.doc(address)
        if (
            record.get_first("site") != frappe.local.site
            or record.get_first("generation") != INDEX_GENERATION
        ):
            continue
        result.append(
            {field: record.get_first(field) for field in ("document", "revision", "original_sha256")}
        )
    return result
