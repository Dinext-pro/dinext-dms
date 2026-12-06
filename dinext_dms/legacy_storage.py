"""One-off transfer of Dinext's legacy Document Management data."""

import hashlib
import posixpath
import os
import re
import stat
from pathlib import Path
from urllib.parse import unquote, urlsplit

import frappe
from frappe.model.dynamic_links import get_dynamic_links
from frappe.model.rename_doc import get_link_fields

from dinext_dms import constants as c
from dinext_dms.storage import read_blob, remove_blob, write_blob

_LEGACY_DOCUMENT = "Document"
_LEGACY_VERSION = "Document Version"
_INTERMEDIATE_VERSION = "Dinext Document Version"
_LEGACY_TAG = "Document Tag Link"
_LEGACY_URL = "/private/files/.frappe-managed/"
_LEGACY_KEY = re.compile(r"[0-9a-f]{32}(?:\.[a-z0-9]{1,16})?")
_DOCUMENT_FIELDS = (
    "title", "status", "category", "is_deleted", c.COMPANY, c.MANAGEMENT_MODE,
    c.TARGET_DOCTYPE, c.TARGET_NAME, c.TARGET_CREATION, c.EFFECTIVE, c.WORKING,
)
_VERSION_FIELDS = ("file_checksum", "file_size", "preview_checksum", "preview_status", "ocr_status", "ocr_content")
_AUDIT_FIELDS = ("name", "owner", "creation", "modified", "modified_by", "docstatus")
_SLOTS = {
    "original": ("attachment", "file_checksum", c.MAX_FILE_SIZE),
    "preview": ("preview_attachment", "preview_checksum", 100 * 1024 * 1024),
}


def transfer(phase="plan"):
    """Run via bench execute. Plan and verify only read data. Copy and cleanup require maintenance mode."""
    if phase not in ("plan", "copy", "verify", "cleanup"):
        raise frappe.ValidationError("Choose plan, copy, verify or cleanup.")
    writing = phase in ("copy", "cleanup")
    if writing and not frappe.conf.maintenance_mode:
        raise frappe.ValidationError("Enable maintenance mode and stop legacy workers before writing.")

    try:
        if writing:
            # Serialize operator commands until the transaction completes.
            frappe.db.get_value("DocType", _LEGACY_DOCUMENT, "name", for_update=True)

        documents = (
            frappe.get_all(
                _LEGACY_DOCUMENT,
                filters={
                    c.MANAGEMENT_MODE: ("is", "set"),
                    **({c.OWNER_FIELD: ("is", "not set")} if frappe.db.has_column(_LEGACY_DOCUMENT, c.OWNER_FIELD) else {}),
                },
                fields=[*_AUDIT_FIELDS, *_DOCUMENT_FIELDS],
                order_by="name",
            )
            if frappe.db.has_column(_LEGACY_DOCUMENT, c.MANAGEMENT_MODE)
            else []
        )
        report = {"phase": phase, "documents": len(documents), "versions": 0, "files": 0}
        if documents:
            report.update(_transfer_documents(documents, phase))
        if writing:
            frappe.db.commit()
        return report
    except BaseException:
        if writing:
            frappe.db.rollback()
        raise


def _transfer_documents(documents, phase):
    if any(row.get(c.MANAGEMENT_MODE) not in c.MODES for row in documents):
        raise frappe.ValidationError("A legacy Document has an unsupported management mode.")

    document_ids = {row.name for row in documents}
    versions = frappe.get_all(
        _LEGACY_VERSION,
        filters={"parenttype": _LEGACY_DOCUMENT, "parent": ("in", sorted(document_ids))},
        fields=[*_AUDIT_FIELDS, *_VERSION_FIELDS, "parent", "parentfield", "attachment", "preview_attachment"],
    )
    if any(row.parentfield != "versions" for row in versions):
        raise frappe.ValidationError("A legacy Document Version row has an unexpected parent field.")
    by_version = {row.name: row for row in versions}
    files = _owned_files(document_ids, by_version)
    revisions = _verify_revisions(documents, by_version, files)
    retired = _retired_rows(document_ids, by_version, files)
    _check_references(retired, revisions, [file.file_url for file in files.values()])

    if phase != "plan":
        for doctype in (c.LEGACY_DOCUMENT, _INTERMEDIATE_VERSION, c.TAG_LINK):
            if not frappe.db.table_exists(doctype):
                raise frappe.ValidationError(f"Install the {doctype} schema before copying legacy records.")

    verify = phase in ("verify", "cleanup")
    legacy_root = _directory("files", ".frappe-managed")
    quarantine = _directory("dinext_dms_legacy_quarantine")
    if versions and not legacy_root.is_dir():
        raise frappe.ValidationError("The legacy managed file directory is unavailable.")

    moves = []
    for version in versions:
        original = files[(version.name, "attachment")]
        values = {
            **{field: version.get(field) for field in (*_AUDIT_FIELDS, *_VERSION_FIELDS)},
            "document": version.parent,
            "original_id": original.name,
            "file_name": original.file_name,
        }
        for kind, (attachment, digest, limit) in _SLOTS.items():
            file = files.get((version.name, attachment))
            if not file:
                continue
            key = file.file_url.removeprefix(_LEGACY_URL)
            source = legacy_root / key
            backup = quarantine / key
            path = _legacy_source(source, backup, verify)
            content = _read_legacy_blob(path, version.get(digest), file.file_size, limit)
            if phase == "copy" or verify:
                _copy_blob(version.name, kind, version.get(digest), content, verify=verify)
            moves.append((source, backup))

        _copy_row(_INTERMEDIATE_VERSION, values, phase)

    for document in documents:
        _copy_row(c.LEGACY_DOCUMENT, document, phase)

    for tag in _rows(_LEGACY_TAG, retired.get(_LEGACY_TAG, set()), [*_AUDIT_FIELDS, "parent", "tag", "idx"]):
        tag.update(parenttype=c.LEGACY_DOCUMENT, parentfield="tags")
        _copy_row(c.TAG_LINK, tag, phase)

    if phase == "cleanup":
        _quarantine_files(quarantine, moves)
        for doctype, names in retired.items():
            if names:
                frappe.db.delete(doctype, {"name": ("in", sorted(names))})
        if "__global_search" in frappe.db.get_tables():
            table = frappe.qb.Table("__global_search")
            for doctype, names in retired.items():
                if names:
                    frappe.qb.from_(table).delete().where(
                        (table.doctype == doctype) & table.name.isin(sorted(names))
                    ).run()

    return {"versions": len(versions), "files": len(files), "revisions": len(revisions)}


def _rows(doctype, names, fields):
    return frappe.get_all(doctype, filters={"name": ("in", sorted(names))}, fields=fields) if names else []


def _owned_files(documents, versions):
    if frappe.db.exists(
        "File", {"attached_to_doctype": _LEGACY_DOCUMENT, "attached_to_name": ("in", sorted(documents))}
    ):
        raise frappe.ValidationError("A legacy Document has a direct File attachment.")

    owned = {}
    fields = [
        "name", "file_name", "file_url", "file_size", "thumbnail_url",
        "attached_to_name", "attached_to_field", "is_private", "is_folder",
    ]
    attached = frappe.get_all(
        "File", filters={"attached_to_doctype": _LEGACY_VERSION, "attached_to_name": ("in", sorted(versions))}, fields=fields
    ) if versions else []
    for file in attached:
        version = versions[file.attached_to_name]
        slot = (version.name, file.attached_to_field)
        if (
            file.attached_to_field not in {slot[0] for slot in _SLOTS.values()}
            or file.file_url != version.get(file.attached_to_field)
            or not isinstance(file.file_url, str)
            or not file.file_url.startswith(_LEGACY_URL)
            or not _LEGACY_KEY.fullmatch(file.file_url.removeprefix(_LEGACY_URL))
            or not file.is_private or file.is_folder or file.thumbnail_url or not file.file_name
            or slot in owned
        ):
            raise frappe.ValidationError(f"File {file.name} has ambiguous legacy ownership.")
        owned[slot] = file

    for version in versions.values():
        for kind, (attachment, digest, _) in _SLOTS.items():
            file = owned.get((version.name, attachment))
            if not file and (kind == "original" or version.get(attachment) or version.get(digest)):
                raise frappe.ValidationError(f"Legacy {kind} metadata does not match version {version.name}.")
            if file and kind == "original" and file.file_size != version.file_size:
                raise frappe.ValidationError(f"Legacy original size does not match version {version.name}.")

    paths = {file.file_url: file.name for file in owned.values()}
    if len(paths) != len(owned):
        raise frappe.ValidationError("Two legacy File rows share a storage path.")
    if paths:
        _check_file_aliases(paths)
    return owned


def _check_file_aliases(paths):
    legacy_paths = {_local_file_path(url): name for url, name in paths.items()}
    for row in frappe.get_all("File", fields=["name", "file_url", "thumbnail_url"]):
        if any(
            path in legacy_paths and (column == "thumbnail_url" or row.name != legacy_paths[path])
            for column in ("file_url", "thumbnail_url")
            if (path := _local_file_path(row.get(column))) is not None
        ):
            raise frappe.ValidationError(f"File {row.name} references a shared legacy path.")


def _local_file_path(url):
    if not url:
        return None
    try:
        path = posixpath.normpath(unquote(urlsplit(url).path))
    except ValueError:
        return None
    for prefix, directory in (("/private/files/", "private"), ("/files/", "public")):
        if path.startswith(prefix):
            return Path(frappe.get_site_path(directory, "files", path.removeprefix(prefix))).resolve()
    return None


def _verify_revisions(documents, versions, files):
    revisions = frappe.get_all(
        c.REVISION,
        filters={"document": ("in", [doc.name for doc in documents])},
        fields=["name", "document", "source_version_id", "original_file", "original_sha256"],
    )
    by_revision = {row.name: row for row in revisions}
    for row in revisions:
        version = versions.get(row.source_version_id)
        original = files.get((row.source_version_id, "attachment"))
        if (
            not version or version.parent != row.document or not original
            or row.original_file != original.name or row.original_sha256 != version.file_checksum
        ):
            raise frappe.ValidationError(f"Legacy source identity does not match revision {row.name}.")
    for document in documents:
        for field in (c.WORKING, c.EFFECTIVE):
            name = document.get(field)
            if name and (name not in by_revision or by_revision[name].document != document.name):
                raise frappe.ValidationError(f"{document.name} points to a revision of another document.")
    return by_revision


def _retired_rows(documents, versions, files):
    retired = {
        _LEGACY_TAG: set(),
        _LEGACY_VERSION: set(versions),
        _LEGACY_DOCUMENT: documents,
        "File": {row.name for row in files.values()},
    }
    for doctype, parentfield in (
        (_LEGACY_TAG, "tags"),
        ("Document Role Access", "roles_with_access"),
        ("Document Department Access", "departments_with_access"),
    ):
        rows = frappe.get_all(
            doctype, filters={"parent": ("in", sorted(documents)), "parenttype": _LEGACY_DOCUMENT},
            fields=["name", "parentfield"],
        )
        if any(row.parentfield != parentfield for row in rows):
            raise frappe.ValidationError(f"A legacy {doctype} row has an unexpected parent field.")
        retired[doctype] = {row.name for row in rows}

    for doctype in ("Document Page", "Document Chunk"):
        rows = frappe.get_all(
            doctype, filters={"document": ("in", sorted(documents))}, fields=["name", "document", "document_version"],
        )
        if any(
            row.document_version and (
                row.document_version not in versions or versions[row.document_version].parent != row.document
            )
            for row in rows
        ):
            raise frappe.ValidationError(f"A legacy {doctype} row refers to a version of another document.")
        retired[doctype] = {row.name for row in rows}

    return retired


def _check_references(retired, revisions, urls):
    if revisions and frappe.db.exists(
        "DocShare", {"share_doctype": c.REVISION, "share_name": ("in", sorted(revisions))}
    ):
        raise frappe.ValidationError("Remove native shares of legacy Dinext revisions before transferring.")
    for field, source in (("original_file", "File"), ("source_version_id", _LEGACY_VERSION)):
        if names := retired[source]:
            _reject_reference(c.REVISION, {field: ("in", sorted(names))}, retired, set(revisions))

    dynamic_fields = get_dynamic_links()
    revision_ids = set(revisions)
    for target, names in retired.items():
        if not names:
            continue
        if frappe.db.exists("DocShare", {"share_doctype": target, "share_name": ("in", sorted(names))}):
            raise frappe.ValidationError(f"Remove native shares for legacy {target} records before transferring.")
        for field in get_link_fields(target):
            meta_field = frappe.get_meta(field.parent).get_field(field.fieldname)
            if not meta_field or meta_field.fieldtype != "Link" or meta_field.options != target:
                continue
            preserve = set()
            if (field.parent, field.fieldname) in ((c.REVISION, "document"), (c.REVISION, "original_file")):
                preserve = revision_ids
            elif (field.parent, field.fieldname) == (c.REFERENCE, "document"):
                continue  # The app-owned reference keeps the same document identifier.
            _reject_reference(field.parent, {field.fieldname: ("in", sorted(names))}, retired, preserve)

        for field in dynamic_fields:
            _reject_reference(
                field.parent, {field.options: target, field.fieldname: ("in", sorted(names))}, retired, set()
            )

    if urls:
        for doctype, parent_field in (("DocField", "parent"), ("Custom Field", "dt")):
            for field in frappe.get_all(
                doctype, filters={"fieldtype": ("in", ["Attach", "Attach Image"])},
                fields=[parent_field, "fieldname"],
            ):
                parent = field[parent_field]
                meta_field = frappe.get_meta(parent).get_field(field.fieldname)
                if meta_field and meta_field.fieldtype in ("Attach", "Attach Image"):
                    _reject_reference(parent, {field.fieldname: ("in", urls)}, retired, set())

    # The framework stores Version references in Data fields.
    history = frappe.qb.DocType("Version")
    previous = []
    for target, names in retired.items():
        if names:
            previous.extend(
                frappe.qb.from_(history).select(history.name)
                .where((history.ref_doctype == target) & history.docname.isin(sorted(names)))
                .run(pluck=True)
            )
    retired["Version"] = set(previous)


def _reject_reference(doctype, filters, retired, preserve):
    meta = frappe.get_meta(doctype)
    if meta.issingle:
        record = frappe.db.get_singles_dict(doctype)
        matches = all(
            record.get(field) in expected[1] if isinstance(expected, tuple) else record.get(field) == expected
            for field, expected in filters.items()
        )
        external = matches
    elif getattr(meta, "is_virtual", 0) or not frappe.db.table_exists(doctype):
        return
    else:
        excluded = retired.get(doctype, set()) | preserve
        if excluded:
            filters["name"] = ("not in", sorted(excluded))
        external = frappe.db.exists(doctype, filters)

    if external:
        raise frappe.ValidationError(f"{doctype} has an external reference to a legacy Dinext record.")


def _copy_blob(version_name, kind, checksum, content, *, verify):
    try:
        stored = read_blob(version_name, kind, checksum, expected_size=len(content))
    except frappe.DoesNotExistError:
        if verify:
            raise
        actual_checksum = write_blob(version_name, kind, content)
        frappe.db.after_rollback.add(lambda: remove_blob(version_name, kind, actual_checksum))
        stored = read_blob(version_name, kind, checksum, expected_size=len(content))
    if stored != content:
        raise frappe.ValidationError(f"Copied blob differs for {version_name}.")


def _copy_row(doctype, values, phase):
    if phase == "plan":
        return
    existing = frappe.db.get_value(doctype, values["name"], list(values), as_dict=True)
    if existing == values:
        return
    if existing or phase != "copy":
        raise frappe.ValidationError(f"{doctype} {values['name']} does not match the legacy record.")
    # Keep the original names and timestamps without invoking ingestion or Workflow hooks.
    frappe.get_doc({"doctype": doctype, **values}).db_insert()


def _directory(*parts):
    root = Path(frappe.get_site_path("private")).resolve(strict=True)
    directory = root.joinpath(*parts)
    if directory.resolve() != directory:
        raise frappe.ValidationError("The legacy storage or quarantine is a symbolic link.")
    return directory


def _legacy_source(source, backup, verify):
    if source.is_symlink() or backup.is_symlink() or (source.exists() and backup.exists()):
        raise frappe.ValidationError("The legacy file and quarantine have ambiguous ownership.")
    if verify and backup.exists():
        return backup
    return source


def _read_legacy_blob(path, checksum, size, max_size):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= max_size:
                raise frappe.ValidationError(f"Legacy blob {path.name} is shared or has an invalid size.")
            content = stream.read(max_size + 1)
    except OSError as exc:
        raise frappe.ValidationError(f"Legacy blob {path.name} could not be opened safely.") from exc
    if len(content) != size or len(content) > max_size or hashlib.sha256(content).hexdigest() != checksum:
        raise frappe.ValidationError(f"Legacy blob {path.name} failed its integrity check.")
    return content


def _quarantine_files(directory, moves):
    if not moves:
        return
    directory.mkdir(mode=0o700, exist_ok=True)
    if stat.S_IMODE(directory.stat().st_mode) & 0o077:
        raise frappe.ValidationError("The legacy quarantine must be private to the site user.")
    for source, backup in moves:
        if source.exists():
            source.rename(backup)
            frappe.db.after_rollback.add(lambda source=source, backup=backup: backup.rename(source))
