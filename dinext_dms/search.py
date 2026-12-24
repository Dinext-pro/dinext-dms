"""Private full-text index of the site's effective document revisions."""

import json
import re
import shutil
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import frappe
from document_management.search.query import TextQuery, build_natural_query, fold_text, make_excerpt
from filelock import FileLock

from dinext_dms import authors, constants as c
from dinext_dms.revisions import is_published_revision, revision_text
from dinext_dms.versions import version_fields, version_filters

INDEX_GENERATION = "2"
ANALYZER_VERSION = "4"
LEMMA_FIELDS = ("title_lemmas", "content_lemmas")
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


def _index_root():
    return Path(frappe.get_site_path("private", "dinext_dms_search"))


def index_state():
    try:
        state = json.loads((_index_root() / "text-state.json").read_text())
    except (OSError, ValueError):
        return {}
    for key in ("active", "building"):
        if key in state and not re.fullmatch(r"[0-9]+_[a-z-]+_[0-9a-f]{32}", state[key]):
            return {}
    return state


def _save_state(state):
    # All writers hold index.lock, readers see only complete manifests.
    path = _index_root() / ".text-state"
    path.write_text(json.dumps(state))
    path.replace(_index_root() / "text-state.json")


def _languages(generation):
    if generation == INDEX_GENERATION:
        return ()
    return tuple(generation.split("_")[1].split("-"))


def morphology_index_ready():
    from dinext_dms.portal_search import active_languages

    generation = index_state().get("active")
    return bool(
        generation
        and generation.startswith(ANALYZER_VERSION + "_")
        and _languages(generation) == active_languages()
        and _index_path(generation).is_dir()
    )


def _active_generation():
    generation = index_state().get("active")
    if generation and generation.startswith(ANALYZER_VERSION + "_") and _index_path(generation).is_dir():
        from dinext_dms.portal_search import active_languages

        if set(_languages(generation)).intersection(active_languages()):
            return generation
    return INDEX_GENERATION


def _index_path(generation=INDEX_GENERATION):
    return _index_root() / f"gen-{generation}"


def _schema(generation=INDEX_GENERATION):
    import tantivy

    schema = tantivy.SchemaBuilder()
    for field in (*IDENTITY_FIELDS, "source_snapshot"):
        schema.add_text_field(field, stored=True, tokenizer_name="raw")
    for field in INDEX_FIELDS:
        schema.add_text_field(field)
    if generation != INDEX_GENERATION:
        for field in LEMMA_FIELDS:
            schema.add_text_field(field)
    return schema.build()


def _snapshot(title, text):
    return sha256((title + "\0" + text).encode()).hexdigest()


def _record(revision, revision_name, text, generation):
    import tantivy

    record = tantivy.Document()
    record.add_text("document", revision.document)
    record.add_text("revision", revision_name)
    record.add_text("original_sha256", revision.original_sha256)
    record.add_text("site", frappe.local.site)
    record.add_text("generation", generation)
    title = " ".join(filter(None, (revision.title, revision.document_number)))
    record.add_text("source_snapshot", _snapshot(title, text))
    record.add_text("title", title)
    record.add_text("title_normalized", fold_text(title))
    record.add_text("content", text)
    record.add_text("content_normalized", fold_text(text))
    if generation != INDEX_GENERATION:
        from dinext_common.portal.language import indexed_terms

        languages = _languages(generation)
        profile = languages[0] if len(languages) == 1 else languages
        record.add_text("title_lemmas", indexed_terms(title, profile))
        record.add_text("content_lemmas", indexed_terms(text, profile))
    return record


def index_revision(revision_name, *, generation=None):
    """Index a committed effective revision. Publication and OCR jobs share this path."""
    revision = frappe.db.get_value(c.REVISION, revision_name, REVISION_FIELDS, as_dict=True)
    if not revision or not revision.sealed_at or not is_published_revision(revision):
        return False

    root = _index_root()
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    with FileLock(str(root / "index.lock"), timeout=15):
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
            not parent
            or parent.get(c.OWNER_FIELD) != c.PROVIDER
            or parent.is_deleted
            or parent.get(c.EFFECTIVE) != revision_name
        ):
            return False
        revision = frappe.db.get_value(
            c.REVISION, revision_name, REVISION_FIELDS, as_dict=True, for_update=True
        )
        if not revision or not revision.sealed_at or not is_published_revision(revision):
            return False
        original = frappe.db.get_value(
            c.VERSION,
            version_filters(
                revision.document, name=revision.source_version_id, attachment=revision.original_file
            ),
            version_fields("file_checksum", "ocr_content"),
            as_dict=True,
            for_update=True,
        )
        if not original or not revision.original_sha256 or original.file_checksum != revision.original_sha256:
            return False
        generations = [generation or INDEX_GENERATION]
        if generation is None:
            state = index_state()
            if state:
                from dinext_dms.portal_search import active_languages

                if active_languages():
                    generations.extend(state[key] for key in ("active", "building") if state.get(key))
        text = revision_text(revision, original.ocr_content)
        for target in generations:
            _write_record(revision, revision_name, text, target)
    return True


def _write_record(revision, revision_name, text, generation):
    import tantivy

    path = _index_path(generation)
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    index = (
        tantivy.Index.open(str(path))
        if tantivy.Index.exists(str(path))
        else tantivy.Index(_schema(generation), path=str(path))
    )
    writer = index.writer()
    writer.delete_documents_by_term("document", revision.document)
    writer.add_document(_record(revision, revision_name, text, generation))
    writer.commit()


def rebuild_morphology(force=False):
    """Publish a fresh immutable generation name. New OCR and releases dual-write while it builds."""
    import tantivy

    from dinext_dms.portal_search import active_languages

    root = _index_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_lock = FileLock(str(root / "index.lock"), timeout=30)
    with FileLock(str(root / "rebuild.lock"), timeout=3600):
        languages = active_languages(refresh=True)
        if not languages or (not force and morphology_index_ready()):
            return 0
        generation = f"{ANALYZER_VERSION}_{'-'.join(languages)}_{uuid4().hex}"
        path = _index_path(generation)
        with write_lock:
            state = index_state()
            previous = state.get("active")
            state.pop("failed", None)
            path.mkdir(mode=0o700)
            tantivy.Index(_schema(generation), path=str(path))
            state["building"] = generation
            _save_state(state)
        try:
            count = 0
            last_name = ""
            filters = {c.OWNER_FIELD: c.PROVIDER, "is_deleted": 0, c.EFFECTIVE: ("is", "set")}
            while rows := frappe.get_all(
                c.DOCUMENT,
                filters={**filters, "name": (">", last_name)},
                fields=["name", c.EFFECTIVE],
                order_by="name",
                page_length=100,
            ):
                for row in rows:
                    count += int(index_revision(row.get(c.EFFECTIVE), generation=generation))
                    frappe.db.commit()
                last_name = rows[-1].name
            with write_lock:
                state.pop("building", None)
                if active_languages(refresh=True) == languages:
                    state.update(active=generation, built=frappe.utils.now())
                _save_state(state)
        except Exception:
            with write_lock:
                state.pop("building", None)
                _save_state({**state, "failed": True})
            raise
        finally:
            # Keep one previous generation for readers already traversing it.
            keep = {index_state().get("active"), previous}
            for old in root.glob("gen-*_?*_*"):
                if old.name[4:] not in keep and re.fullmatch(r"gen-[0-9]+_[a-z-]+_[0-9a-f]{32}", old.name):
                    shutil.rmtree(old, ignore_errors=True)
        return count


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
    generation = _active_generation()
    path = _index_path(generation)
    try:
        if not tantivy.Index.exists(str(path)):
            return []
        index = tantivy.Index.open(str(path))
        searcher = index.searcher()
        search_query = build_natural_query(index, query, INDEX_FIELDS, require_all=True)
        if generation != INDEX_GENERATION and (morph := _morphology_query(TextQuery(query))):
            terms = [
                tantivy.Query.boolean_query(
                    [
                        (tantivy.Occur.Should, tantivy.Query.term_query(index.schema, field, term))
                        for field in LEMMA_FIELDS
                        for term in group
                    ]
                )
                for group in morph.groups
            ]
            if terms:
                inflected = tantivy.Query.boolean_query([(tantivy.Occur.Must, term) for term in terms])
                search_query = tantivy.Query.boolean_query(
                    [
                        (tantivy.Occur.Should, tantivy.Query.boost_query(search_query, 4.0)),
                        (tantivy.Occur.Should, inflected),
                    ]
                )
        hits = searcher.search(search_query, limit=500, count=False).hits
        if not hits and not is_number_query(query):
            fallback = build_natural_query(
                index, query, INDEX_FIELDS, require_all=True, allow_prefix=False, fuzzy=True
            )
            hits = searcher.search(fallback, limit=500, count=False).hits
    except (OSError, ValueError):
        return []

    result = []
    for _, address in hits:
        record = searcher.doc(address)
        if record.get_first("site") != frappe.local.site or record.get_first("generation") != generation:
            continue
        row = {field: record.get_first(field) for field in ("document", "revision", "original_sha256")}
        if with_snapshot:
            row["source_snapshot"] = record.get_first("source_snapshot")
        result.append(row)
    return result


def _morphology_query(matcher):
    if matcher.phrases or matcher.excluded or is_number_query(matcher.query):
        return None
    generation = _active_generation()
    if generation == INDEX_GENERATION:
        return None
    from dinext_common.portal.language import SearchQuery

    from dinext_dms.portal_search import active_languages

    languages = tuple(sorted(set(_languages(generation)).intersection(active_languages())))
    if not languages:
        return None
    return SearchQuery(matcher.query, languages[0] if len(languages) == 1 else languages)


def matches_revision_text(query, title, document_number, text=""):
    matcher = query if isinstance(query, TextQuery) else TextQuery(query)
    if is_number_query(matcher.query) and not matcher.phrases and not matcher.excluded:
        fragment = matcher.query.casefold()
        return any(fragment in (value or "").casefold() for value in (document_number, title, text))
    if matcher.matches(document_number, title, text, fuzzy=True):
        return True
    morph = _morphology_query(matcher)
    return bool(morph and morph.inflected_in(" ".join(filter(None, (document_number, title, text)))))


def match_revision_batch(
    revision_names, matcher, *, include_content, candidates, content_revisions=None, include_author=False,
):
    revisions = frappe.get_all(
        c.REVISION,
        filters={"name": ("in", revision_names)},
        fields=[
            "name",
            "owner",
            "document",
            "title",
            "document_number",
            "source_version_id",
            "original_file",
            "original_sha256",
            "metadata_snapshot",
            "current_field_values",
        ],
    )
    profiles = authors.profiles(row.owner for row in revisions) if include_author else {}
    content_names = {
        row.name
        for row in revisions
        if include_content and (content_revisions is None or row.name in content_revisions)
    }
    source_ids = {
        row.source_version_id for row in revisions if row.name in content_names and row.source_version_id
    }
    sources = {}
    if source_ids:
        sources = {
            row.name: row
            for row in frappe.get_all(
                c.VERSION,
                filters=version_filters(name=("in", sorted(source_ids))),
                fields=version_fields("name", "document", "original_id", "file_checksum", "ocr_content"),
            )
        }
    return {
        row.name
        for row in revisions
        if revision_search_excerpt(
            matcher,
            row,
            include_content=row.name in content_names,
            candidate=candidates.get(row.document),
            sources=sources,
            author=profiles.get(row.owner),
        )
        is not None
    }


def revision_search_excerpt(matcher, record, *, include_content, candidate=None, sources=None, author=None):
    """Match live revision text. Callers must authorize the revision before returning the excerpt."""
    if matcher.terms and not matcher.excluded and matcher.query.casefold() in record.document.casefold():
        return record.document
    if author and not matcher.excluded:
        email = (author.email or "").strip()
        if (email and matcher.query.casefold() == email.casefold()) or matcher.matches("", author.full_name or ""):
            return authors.label(author)
    title = " ".join(filter(None, (record.title, record.document_number)))
    title_matches = matches_revision_text(matcher, record.title, record.document_number)
    if not include_content or (title_matches and not matcher.excluded):
        return title if title_matches else None
    if sources is None:
        source = frappe.db.get_value(
            c.VERSION,
            version_filters(record.document, name=record.source_version_id, attachment=record.original_file),
            version_fields("file_checksum", "ocr_content"),
            as_dict=True,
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
        and candidate
        and candidate["revision"] == record.name
        and candidate["original_sha256"] == record.original_sha256
        and candidate["source_snapshot"] == _snapshot(title, text)
    )
    if not indexed_match and not matches_revision_text(matcher, record.title, record.document_number, text):
        return None
    morph = _morphology_query(matcher)
    if morph and morph.inflected_in(text or title):
        from dinext_common.portal.language import excerpt

        return excerpt(text or title, morph, maximum=280)
    return make_excerpt(text or title, matcher.query, maximum=280)
