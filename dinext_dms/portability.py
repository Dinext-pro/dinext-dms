"""Transfer selected Dinext revisions through the Document Management v2 ZIP format."""

import json
import re
import time
import unicodedata
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

import frappe
from frappe import _
from frappe.core.api.file import get_max_extract_size, get_max_file_size
from frappe.sessions import get_expiry_in_seconds
from frappe.utils import cint
from werkzeug.wrappers import Response
from werkzeug.wsgi import FileWrapper

from document_management.frappe_document_management.utils import archive_portability as archive
from dinext_dms import constants as c
from dinext_dms.access import category_allowed, require_document, require_revision, roles
from dinext_dms.identity import fingerprint
from dinext_dms.ingestion import ingest, resolve_destination, validate_upload, validated_operation
from dinext_dms.lifecycle import document_dates
from dinext_dms.revisions import read_original
from dinext_dms.storage import MAX_PREVIEW_SIZE, read_blob, version_for


_KEY = re.compile(r"[0-9a-f]{32}")


def _invalid():
    frappe.throw(_("Invalid document archive or version selection."))


def _denied():
    frappe.throw(_("This document package is unavailable."), frappe.PermissionError)


def _actor():
    actor = frappe.session.user
    if actor in (None, "Guest"):
        _denied()
    return actor


def _editor():
    actor = _actor()
    if actor != "Administrator" and c.EDITOR not in roles(actor):
        _denied()


def _package_root():
    return Path(frappe.get_site_path("private", "dinext_dms_packages"))


def max_import_size():
    return min(get_max_file_size(), archive.MAX_ARCHIVE_SIZE)


def _max_extracted_size():
    return min(get_max_extract_size(), archive.MAX_UNCOMPRESSED_SIZE)


def _import_session():
    sid = frappe.session.get("sid")
    if not sid or sid in ("Guest", frappe.session.user):
        _denied()
    return fingerprint(sid)


def _package_expiry(path, meta):
    if meta["kind"] == "export":
        hours = cint(frappe.get_cached_value(c.SETTINGS, c.SETTINGS, "export_retention_hours"))
        if hours <= 0:
            return None
        created = meta.get("created_at")
        if type(created) is not int:
            created = int(path.stat().st_mtime)
        return created + hours * 3600
    return meta["expires_at"]


@contextmanager
def _new_package(kind):
    root = _package_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = uuid4().hex
    path = root / (key + ".zip")
    sidecar = path.with_suffix(".json")
    meta = {"kind": kind, "owner": _actor(), "created_at": int(time.time())}
    if kind == "import":
        meta["session"] = _import_session()
        meta["expires_at"] = meta["created_at"] + get_expiry_in_seconds()
    try:
        path.touch(mode=0o600, exist_ok=False)
        yield key, path, meta
        with sidecar.open("x", encoding="utf-8") as file:
            json.dump(meta, file)
    except BaseException:
        path.unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)
        raise


def _get_package(key, kind):
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        _denied()
    path = _package_root() / (key + ".zip")
    try:
        meta = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        _denied()
    if not isinstance(meta, dict) or meta.get("owner") != _actor() or meta.get("kind") != kind or not path.is_file():
        _denied()
    try:
        expires = _package_expiry(path, meta)
    except (FileNotFoundError, KeyError):
        _denied()
    if not (kind == "export" and expires is None) and (type(expires) is not int or time.time() >= expires):
        _denied()
    if kind == "import" and meta.get("session") != _import_session():
        _denied()
    return path, meta


def cleanup_expired_packages():
    root = _package_root()
    now = time.time()
    cutoff = now - get_expiry_in_seconds()
    for path in root.glob("*.zip"):
        if not _KEY.fullmatch(path.stem):
            continue
        try:
            meta = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
            expires = _package_expiry(path, meta)
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            if not path.exists() or path.stat().st_mtime > cutoff:
                continue
        else:
            if (meta["kind"] == "export" and expires is None) or (type(expires) is int and expires > now):
                continue
        path.with_suffix(".json").unlink(missing_ok=True)
        path.unlink(missing_ok=True)


def _list(value, limit=archive.MAX_ARCHIVE_MEMBERS):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            _invalid()
    if not isinstance(value, list) or not 1 <= len(value) <= limit:
        _invalid()
    return value


def _text(value, limit=140):
    if not isinstance(value, str) or not 0 < len(value) <= limit or value != value.strip():
        _invalid()
    if any(ord(char) < 32 or char in "<>" for char in value):
        _invalid()
    return value


def _component(value, limit=140):
    value = _text(value, limit)
    if value in (".", "..") or any(char in value for char in "\\/:"):
        _invalid()
    return value


def _unique(value):
    return unicodedata.normalize("NFC", value).casefold()


def _inspect(zf):
    """Expose only importable metadata and verify even the unselected members."""
    infos = zf.infolist()
    if len(infos) > archive.MAX_ARCHIVE_MEMBERS or sum(i.file_size for i in infos) > _max_extracted_size():
        _invalid()
    if any(i.compress_type not in (0, ZIP_DEFLATED) or (i.external_attr >> 28) == 10 for i in infos):
        _invalid()
    if len({_unique(i.filename) for i in infos}) != len(infos):
        _invalid()
    manifest = archive.read_archive_manifest(zf)
    documents = _list(manifest.get("documents"), archive.MAX_DOCUMENTS)
    paths = {"manifest.json"}
    result = []
    source_names = set()
    upload_limit = get_max_file_size()
    for entry in documents:
        if not isinstance(entry, dict) or not isinstance(entry.get("metadata"), dict):
            _invalid()
        source = _component(entry.get("source_name"))
        if _unique(source) in source_names:
            _invalid()
        source_names.add(_unique(source))
        metadata = entry["metadata"]
        title = _text(metadata.get("title") or source)
        dates = document_dates(metadata.get("expiry_date"), metadata.get("review_date"))
        versions = []
        numbers = set()
        for item in _list(entry.get("versions")):
            if not isinstance(item, dict):
                _invalid()
            number = item.get("version_number")
            if type(number) is int:
                number = str(number)
            number = _component(number)
            if _unique(number) in numbers:
                _invalid()
            numbers.add(_unique(number))
            for kind in ("original", "preview"):
                member = item.get(kind)
                if member is None and kind == "preview":
                    continue
                if not isinstance(member, dict):
                    _invalid()
                filename = _component(member.get("filename"), 180)
                expected = f"documents/{source}/{number}/{kind}/{filename}"
                limit = upload_limit if kind == "original" else MAX_PREVIEW_SIZE
                if (
                    expected != member.get("path") or expected in paths
                    or type(member.get("size")) is not int or not 0 < member["size"] <= limit
                    or not isinstance(member.get("checksum"), str) or not re.fullmatch("[0-9a-f]{64}", member["checksum"])
                ):
                    _invalid()
                paths.add(expected)
                archive.copy_archive_member(zf, member)
            original = item["original"]
            field_values = item.get("document_fields") or {}
            if not isinstance(field_values, dict):
                _invalid()
            field_values = {key: value for key, value in field_values.items()
                            if key not in {c.MANAGEMENT_MODE, "management_mode"}}
            version = {"version": number, "filename": original["filename"], "sha256": original["checksum"],
                       "size": original["size"], "title": _text(item.get("title") or title)}
            if field_values:
                version["field_values"] = field_values
            versions.append(version)
        result.append({"document": source, "title": title, "versions": versions, **dates})
    if paths != set(zf.namelist()):
        _invalid()
    return result


@contextmanager
def _open_archive(path):
    try:
        with ZipFile(path) as zf:
            yield zf
    except (BadZipFile, UnicodeError, ValueError, RecursionError, NotImplementedError, zlib.error) as error:
        raise frappe.ValidationError(_("The document archive is damaged or unsupported.")) from error


def _expires(path, meta):
    expires = _package_expiry(path, meta)
    return datetime.fromtimestamp(expires, timezone.utc).isoformat() if expires is not None else None


@frappe.whitelist(methods=["POST"])
def preview_import():
    _editor()
    upload = frappe.request.files.get("file")
    if upload is None:
        _invalid()
    limit = max_import_size()
    with _new_package("import") as (key, path, meta):
        size = 0
        with path.open("wb") as target:
            while chunk := upload.stream.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    _invalid()
                target.write(chunk)
        with _open_archive(path) as zf:
            documents = _inspect(zf)
    return {"package_id": key, "expires_at": _expires(path, meta), "documents": documents}


def _export_source(document, revision=None):
    parent = frappe.get_doc(c.DOCUMENT, _text(document))
    require_document(parent)
    name = revision or parent.get(c.EFFECTIVE)
    if not name:
        frappe.throw(_("Select a sealed revision to export."))
    record = frappe.get_doc(c.REVISION, _text(name))
    if record.document != parent.name:
        _denied()
    require_revision(record, parent=parent)
    if not record.sealed_at:
        frappe.throw(_("Select a sealed revision to export."))
    return parent, record


def _export_projection(parent, revision):
    from dinext_dms.document_fields import managed_payload
    from dinext_dms.revisions import revision_fields

    visible = managed_payload(parent, revision)["values"]
    return {
        "dates": {key: visible[key] for key in ("expiry_date", "review_date") if key in visible},
        "fields": {key: visible[key] for key in revision_fields(revision) if key in visible},
    }


def _export_versions(zf, rows, previews):
    limit = archive.MAX_UNCOMPRESSED_SIZE
    documents = {}
    pins = []
    seen = set()
    size = 0
    for row in rows:
        if not isinstance(row, dict):
            _invalid()
        parent, revision = _export_source(row.get("document"), row.get("revision"))
        if revision.name in seen:
            _invalid()
        seen.add(revision.name)
        number = _component(str(revision.revision_number))
        source = _component(revision.document)
        projection = _export_projection(parent, revision)
        entry = documents.setdefault(source, {
            "source_name": source, "creation": str(revision.creation), "modified": str(revision.sealed_at),
            "metadata": {"title": revision.title, **projection["dates"]},
            "versions": [],
        })
        filename, content = read_original(revision)
        filename = _component(filename, 180)
        version = {"version_number": number, "release_date": str(revision.sealed_at)[:10], "title": revision.title}
        size += len(content)
        if size > limit:
            _invalid()
        if projection["fields"]:
            version["document_fields"] = projection["fields"]
        version["original"] = archive.write_archive_member(zf, source, number, "original", filename, content, revision.original_sha256)
        if previews:
            stored = version_for(source, revision.source_version_id)
            if stored.preview_checksum:
                preview = read_blob(stored.name, "preview", stored.preview_checksum)
            elif filename.lower().endswith(".pdf"):
                preview = content
            else:
                preview = None
            if preview:
                size += len(preview)
                if size > limit or not preview.startswith(b"%PDF-"):
                    _invalid()
                version["preview"] = archive.write_archive_member(
                    zf, source, number, "preview", Path(filename).stem + ".pdf", preview
                )
        entry["versions"].append(version)
        pins.append([source, revision.name, revision.original_sha256, fingerprint(projection)])
    for entry in documents.values():
        entry["versions"].sort(key=lambda version: int(version["version_number"]))
        entry["metadata"]["title"] = entry["versions"][-1]["title"]
    manifest = {
        "format": archive.ARCHIVE_FORMAT, "version": archive.ARCHIVE_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(), "dependencies": {"categories": [], "tags": []},
        "documents": list(documents.values()),
    }
    data = json.dumps(manifest, ensure_ascii=False).encode()
    if size + len(data) > limit or len(zf.filelist) + 1 > archive.MAX_ARCHIVE_MEMBERS:
        _invalid()
    if len(documents) > archive.MAX_DOCUMENTS:
        _invalid()
    zf.writestr("manifest.json", data)
    return pins


@frappe.whitelist(methods=["POST"])
def export_package(selection, include_previews=0):
    rows = _list(selection)
    if include_previews not in (0, 1, "0", "1"):
        _invalid()
    with _new_package("export") as (key, path, meta):
        with ZipFile(path, "w", ZIP_DEFLATED) as zf:
            meta["field_projection_version"] = 2
            meta["revisions"] = _export_versions(zf, rows, include_previews in (1, "1"))
        if path.stat().st_size > archive.MAX_ARCHIVE_SIZE:
            frappe.throw(_("The generated document archive is too large."))
    return {"package_id": key, "expires_at": _expires(path, meta),
            "download_url": "/api/method/dinext_dms.portability.download_package?package_id=" + key}


@frappe.whitelist(methods=["GET"])
def download_package(package_id):
    path, meta = _get_package(package_id, "export")
    if meta.get("field_projection_version") != 2:
        frappe.throw(_("Prepare a new archive to download it with your current field permissions."), frappe.PermissionError)
    pins = meta.get("revisions")
    if not isinstance(pins, list) or not pins:
        _denied()
    for pin in pins:
        # Earlier packages do not identify the fields written to the ZIP.
        if not isinstance(pin, list) or len(pin) != 4:
            _denied()
        document, revision, checksum, fields_fingerprint = pin
        parent, record = _export_source(document, revision)
        if (
            record.original_sha256 != checksum
            or fingerprint(_export_projection(parent, record)) != fields_fingerprint
        ):
            _denied()
    response = Response(FileWrapper(path.open("rb")), content_type="application/zip")
    response.headers["Content-Disposition"] = 'attachment; filename="document-archive.zip"'
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _map_versions(documents, mappings):
    source_docs = {doc["document"]: doc for doc in documents}
    selected = {}
    targets = set()
    fields = {"document", "version", "target", "title", "company", "category", "primary_doctype", "primary_name"}
    for row in _list(mappings):
        if not isinstance(row, dict) or set(row) - fields:
            _invalid()
        source = _component(row.get("document"))
        number = _component(row.get("version"))
        if source not in source_docs or source in selected:
            _invalid()
        version = next((v for v in source_docs[source]["versions"] if v["version"] == number), None)
        if not version:
            _invalid()
        target = _text(row["target"]) if row.get("target") else None
        if target:
            if _unique(target) in targets:
                _invalid()
            targets.add(_unique(target))
        destination = {
            "title": _text(row.get("title") or version["title"]), "document": target,
            **{field: _text(row[field]) if row.get(field) else None
               for field in ("company", "category", "primary_doctype", "primary_name")},
        }
        if bool(destination["primary_doctype"]) != bool(destination["primary_name"]):
            _invalid()
        selected[source] = (version, destination)
    if set(source_docs) != set(selected):
        frappe.throw(_("Select exactly one version for each document in the archive."))
    return sorted(selected.items())


def _selected_content(zf, source, version):
    filename = version["filename"]
    path = f"documents/{source}/{version['version']}/original/{filename}"
    content = zf.read(path)
    validate_upload(filename, content)
    return content


@frappe.whitelist(methods=["POST"])
def confirm_import(package_id, mappings, operation_key):
    _editor()
    operation = validated_operation("import-archive", operation_key)
    path, _meta = _get_package(package_id, "import")
    actor = _actor()
    result = []
    with _open_archive(path) as zf:
        documents = _inspect(zf)
        selections = _map_versions(documents, mappings)
        # Parent dates initialize a new card. Existing revision-operation fingerprints stay valid.
        batch = fingerprint(selections)
        dates_by_source = {
            doc["document"]: (doc["expiry_date"], doc["review_date"])
            for doc in documents if doc["expiry_date"] or doc["review_date"]
        }
        # Ingest uses this same lock. Identical concurrent confirmations see the committed revisions.
        frappe.db.get_value("User", actor, "name", for_update=True)
        entries = []
        for index, (source, (version, dest)) in enumerate(selections):
            operation_id = fingerprint([operation, index])
            duplicate = frappe.db.get_value(c.REVISION, {"ingest_key": validated_operation("ingest", operation_id)},
                                            "name", for_update=True)
            if dest["category"] and not category_allowed(dest["category"], actor, roles(actor)):
                _denied()
            if not duplicate:
                resolve_destination(**dest)
            _selected_content(zf, source, version)
            dates = dates_by_source.get(source) if not dest["document"] else None
            entries.append((source, version, dest, operation_id, dates))
        # Any unhandled failure rolls back the request and runs append_version's private blob cleanup.
        for source, version, dest, operation_id, dates in entries:
            field_values = dict(version.get("field_values") or {})
            for field in c.APPROVAL_FIELDS | {c.EFFECTIVE_DATE}:
                field_values.pop(field, None)
            if dates:
                field_values.update({key: value for key, value in zip(("expiry_date", "review_date"), dates) if value})
            try:
                revision = ingest(filename=version["filename"], content=_selected_content(zf, source, version),
                                  operation_id=operation_id, import_fingerprint=batch, field_values=field_values, **dest)
            except frappe.MandatoryError as error:
                frappe.throw(_("{0}: {1}").format(frappe.bold(version["filename"]), str(error)), frappe.MandatoryError)
            result.append({"source": source, "document": revision.document, "revision": revision.name})
    return {"documents": result}
