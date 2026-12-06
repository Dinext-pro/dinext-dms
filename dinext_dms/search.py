"""Private full-text index of the site's effective document revisions."""

from hashlib import sha256
from pathlib import Path

import frappe
from document_management.search.query import TextQuery, build_natural_query, fold_text, make_excerpt
from filelock import FileLock

from dinext_dms import constants as c
from dinext_dms.revisions import is_published_revision, revision_text
from dinext_dms.versions import version_fields, version_filters

INDEX_GENERATION = "2"
INDEX_FIELDS = {"title": 4.0, "title_normalized": 4.0, "content": 1.0, "content_normalized": 1.0}
IDENTITY_FIELDS = ("document", "revision", "original_sha256", "site", "generation")
REVISION_FIELDS = (
    "document",
    "title",
    "document_number",
    "source_version_id",
    "original_file",
    "metadata_snapshot",
    "current_field_values",
    "original_sha256",
    "sealed_at",
    "workflow_state",
    "publication_status",
    "approval_outcome",
    "review_requested",
    "superseded_by",
    "docstatus",
)


def _index_path():
    return Path(frappe.get_site_path("private", "dinext_dms_search", f"gen-{INDEX_GENERATION}"))


def _schema():
    import tantivy

    schema = tantivy.SchemaBuilder()
    for field in (*IDENTITY_FIELDS, "source_snapshot"):
        schema.add_text_field(field, stored=True, tokenizer_name="raw")
    for field in INDEX_FIELDS:
        schema.add_text_field(field)
    return schema.build()


def _snapshot(title, text):
    return sha256((title + "\0" + text).encode()).hexdigest()


def _record(revision, revision_name, text):
    import tantivy

    record = tantivy.Document()
    record.add_text("document", revision.document)
    record.add_text("revision", revision_name)
    record.add_text("original_sha256", revision.original_sha256)
    record.add_text("site", frappe.local.site)
    record.add_text("generation", INDEX_GENERATION)
    title = " ".join(filter(None, (revision.title, revision.document_number)))
    record.add_text("source_snapshot", _snapshot(title, text))
    record.add_text("title", title)
    record.add_text("title_normalized", fold_text(title))
    record.add_text("content", text)
    record.add_text("content_normalized", fold_text(text))
    return record


def index_revision(revision_name):
    """Index a committed effective revision. Publication and OCR jobs share this path."""
    import tantivy

    revision = frappe.db.get_value(c.REVISION, revision_name, REVISION_FIELDS, as_dict=True)
    if not revision or not revision.sealed_at or not is_published_revision(revision):
        return False

    path = _index_path()
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    with FileLock(str(path / "index.lock"), timeout=5):
        # Serialize publication and indexing in Document -> Revision -> technical Version order.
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
        revision = frappe.db.get_value(c.REVISION, revision_name, REVISION_FIELDS, as_dict=True, for_update=True)
        if not revision or not revision.sealed_at or not is_published_revision(revision):
            return False
        original = frappe.db.get_value(
            c.VERSION,
            version_filters(revision.document, name=revision.source_version_id, attachment=revision.original_file),
            version_fields("file_checksum", "ocr_content"),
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
        writer.add_document(_record(revision, revision_name, revision_text(revision, original.ocr_content)))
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


def is_number_query(query):
    return any(char.isdigit() for char in query) and not any(char.isspace() for char in query)


def candidate_revisions(query, *, with_snapshot=False):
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
        if not hits and not is_number_query(query):
            fallback = build_natural_query(index, query, INDEX_FIELDS, require_all=True, allow_prefix=False, fuzzy=True)
            hits = searcher.search(fallback, limit=500, count=False).hits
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
        row = {field: record.get_first(field) for field in ("document", "revision", "original_sha256")}
        if with_snapshot:
            row["source_snapshot"] = record.get_first("source_snapshot")
        result.append(row)
    return result

def matches_revision_text(query, title, document_number, text=""):
    matcher = query if isinstance(query, TextQuery) else TextQuery(query)
    if is_number_query(matcher.query) and not matcher.phrases and not matcher.excluded:
        fragment = matcher.query.casefold()
        return any(fragment in (value or "").casefold() for value in (document_number, title, text))
    return matcher.matches(document_number, title, text, fuzzy=True)


def match_revision_batch(revision_names, matcher, *, include_content, candidates, content_revisions=None):
    revisions = frappe.get_all(
        c.REVISION, filters={"name": ("in", revision_names)},
        fields=["name", "document", "title", "document_number", "source_version_id", "original_file",
                "original_sha256", "metadata_snapshot", "current_field_values"],
    )
    content_names = {
        row.name for row in revisions
        if include_content and (content_revisions is None or row.name in content_revisions)
    }
    source_ids = {row.source_version_id for row in revisions if row.name in content_names and row.source_version_id}
    sources = {}
    if source_ids:
        sources = {
            row.name: row for row in frappe.get_all(
                c.VERSION, filters=version_filters(name=("in", sorted(source_ids))),
                fields=version_fields("name", "document", "original_id", "file_checksum", "ocr_content"),
            )
        }
    return {
        row.name for row in revisions
        if revision_search_excerpt(
            matcher, row, include_content=row.name in content_names, candidate=candidates.get(row.document), sources=sources,
        ) is not None
    }


def revision_search_excerpt(matcher, record, *, include_content, candidate=None, sources=None):
    """Match live revision text. Callers must authorize the revision before returning the excerpt."""
    if matcher.terms and not matcher.excluded and matcher.query.casefold() in record.document.casefold():
        return record.document
    title = " ".join(filter(None, (record.title, record.document_number)))
    title_matches = matches_revision_text(matcher, record.title, record.document_number)
    if not include_content or (title_matches and not matcher.excluded):
        return title if title_matches else None
    if sources is None:
        source = frappe.db.get_value(
            c.VERSION,
            version_filters(record.document, name=record.source_version_id, attachment=record.original_file),
            version_fields("file_checksum", "ocr_content"), as_dict=True,
        )
    else:
        source = sources.get(record.source_version_id)
        if source and (source.document != record.document or source.original_id != record.original_file):
            return None
    if not source or not record.original_sha256 or source.file_checksum != record.original_sha256:
        return None
    text = revision_text(record, source.ocr_content)
    indexed_match = (
        not is_number_query(matcher.query)
        and candidate and candidate["revision"] == record.name and candidate["original_sha256"] == record.original_sha256
        and candidate["source_snapshot"] == _snapshot(title, text)
    )
    if not indexed_match and not matches_revision_text(matcher, record.title, record.document_number, text):
        return None
    return make_excerpt(text or title, matcher.query, maximum=280)
