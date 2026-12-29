"""Enforce the registered DMS identity at native File entry points."""

from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import unquote

import frappe
from frappe import _
from frappe.core.doctype.file.file import File
from frappe.utils import cint

from dinext_dms import attachment_sources, constants as c, scope_access
from dinext_dms.scope_access import Access

_FILE_CHECK = ContextVar("dinext_dms_native_file_check", default=None)
_RENAMING_PARENT = ContextVar("dinext_dms_renaming_file_parent", default=None)
_CONTEXTS = (c.DOCUMENT, c.VERSION, c.REVISION)
_READ_ACTIONS = {"read", "select", "print", "export", "email", "report"}
_FIELDS = (
    "name", "file_name", "folder", "is_folder", "is_private", "is_home_folder", "is_attachments_folder",
    "file_url", "attached_to_doctype", "attached_to_name", "creation", scope_access.IS_DMS,
)


@contextmanager
def checking_native_file(name):
    token = _FILE_CHECK.set(name)
    try:
        yield
    finally:
        _FILE_CHECK.reset(token)


def _unavailable():
    frappe.throw(_("File is unavailable."), frappe.PermissionError)


def association(file):
    """An original or direct attachment has an identity. A related-record link has none."""
    if file.is_folder:
        return None
    if file.attached_to_doctype in _CONTEXTS:
        return attachment_sources.attached_document(file)
    if file.get(scope_access.IS_DMS) and (pin := attachment_sources.find_registration(file)):
        if pin.document in set(attachment_sources.registered_documents(file)):
            return pin.document, pin.name
    return None


def scoped_attachment(file, *, unresolved_marker=True):
    if association_ref := association(file):
        record = frappe.db.get_value(c.DOCUMENT, association_ref[0], [c.OWNER_FIELD, "category", "folder"], as_dict=True)
        if record:
            return record.get(c.OWNER_FIELD) == c.PROVIDER or (
                not record.get(c.OWNER_FIELD) and bool(record.category or record.folder)
            )
    return unresolved_marker and bool(file.get(scope_access.IS_DMS) and not file.is_folder)


def scope(file, user):
    """None is the ordinary File policy. A known but broken DMS identity is closed."""
    if file.is_folder:
        if not scope_access.is_dms_folder(file):
            return None
        from dinext_dms.access import permission_user
        from dinext_dms.folders import _readable_path

        level = scope_access.folder_level(file.name, user)
        if level == Access.DENY:
            return level
        renamed = _RENAMING_PARENT.get()
        temporary_target = None
        if renamed and file.folder == renamed[1] and file.name.rpartition("/")[0] == renamed[0]:
            temporary_target = f"{file.folder}/{file.file_name}"
        with permission_user(user):
            ancestors = _readable_path(file.name, native_rename=bool(temporary_target), target=temporary_target)
        if not ancestors or any(
            scope_access.is_dms_folder(row) and scope_access.folder_level(row.name, user) < Access.READ
            for row in ancestors[1:]
        ):
            # Native File serializes a physical path as its identifier. The
            # DMS tree uses a separate opaque reference for an orphaned child.
            return Access.DENY
        return level
    from dinext_dms import access
    from dinext_dms.desk_attachments import _selected_revision

    if relation := association(file):
        target, pin = relation
        parent = access._revision_parent(target)
        if parent is None:
            return Access.DENY
        if parent.get(c.OWNER_FIELD) == c.PROVIDER:
            if pin and file.attached_to_doctype == c.VERSION:
                revisions = frappe.get_all(c.REVISION, filters={"document": parent.name, "source_version_id": pin},
                                           pluck="name", limit_page_length=2)
                if len(revisions) != 1:
                    return Access.DENY
                pin = revisions[0]
            revision = _selected_revision(parent, pin, user)
            if not revision:
                return Access.DENY
            if access.document_allowed(parent, user, "edit", revision=revision):
                return Access.FULL
            return Access.READ
        if not parent.get(c.OWNER_FIELD) and (parent.category or parent.get("folder")):
            return scope_access.scope_level(parent.category, parent.get("folder"), user)
    # Incoming edits cannot confer DMS identity. Keep a saved marker closed
    # when the registered revision can no longer be resolved.
    if file.get(scope_access.IS_DMS) and frappe.db.get_value("File", file.name, scope_access.IS_DMS):
        return Access.DENY
    return None


def permission(doc=None, ptype="read", user=None, **kwargs):
    if doc is None or (doc.name and _FILE_CHECK.get() == doc.name) or doc.is_new():
        return None
    user = user or frappe.session.user
    level = scope(doc, user)
    if level is None:
        return None
    if ptype == "share":
        return False
    need = Access.READ if ptype in _READ_ACTIONS else Access.FULL
    return False if level < need else None


def _candidate_files():
    if not frappe.db.has_column("File", scope_access.IS_DMS):
        return []
    return frappe.get_all("File", or_filters=[
        ["File", scope_access.IS_DMS, "=", 1], ["File", "attached_to_doctype", "in", _CONTEXTS],
    ], fields=list(_FIELDS), limit_page_length=0)


def query(user=None, **kwargs):
    user = user or frappe.session.user
    from dinext_dms.access import catalog_target_reads

    with catalog_target_reads():
        denied = [row.name for row in _candidate_files()
                  if permission(frappe.get_doc({"doctype": "File", **row}), "read", user) is False]
    return _exclude("File", denied, user)


def _exclude(doctype, denied, user):
    if not denied:
        return ""
    from frappe.model.db_query import DatabaseQuery

    if not hasattr(DatabaseQuery, "get_final_permission_query_conditions"):
        # On stock Frappe a legacy share can widen a normal list condition.
        # Reject that query rather than disclose a protected DMS record.
        for shares in ({"user": user}, {"everyone": 1}):
            if frappe.db.exists("DocShare", {
                "share_doctype": doctype, "share_name": ("in", denied), **shares,
            }):
                frappe.throw(_("Remove existing shares for protected document records."), frappe.PermissionError)
    return frappe.qb.DocType(doctype).name.notin(denied).get_sql(with_namespace=True, quote_char="`")


class ScopedFile(File):
    def before_insert(self):
        if scoped_attachment(self):
            if (self.get("file_url") or "").startswith("/files/"):
                _unavailable()
            self.is_private = 1
        return super().before_insert()

    def after_rename(self, old, new, merge=False):
        active = frappe.flags.dms_folder_renames or {}
        if active.get(new) != (old, self.creation):
            return super().after_rename(old, new, merge)
        frappe.local.dinext_dms_access_folders = None
        token = _RENAMING_PARENT.set((old, new))
        try:
            return super().after_rename(old, new, merge)
        finally:
            _RENAMING_PARENT.reset(token)
            frappe.local.dinext_dms_access_folders = None

    def has_permission(self, permtype="read", *, debug=False, user=None):
        if permission(self, permtype, user) is False:
            return False
        return super().has_permission(permtype, debug=debug, user=user)

    def is_downloadable(self):
        if permission(self, "read") is False or not super().is_downloadable():
            return False
        request = getattr(frappe.local, "request", None)
        path = unquote(getattr(request, "path", "") or "")
        return url_read_allowed(path if path.startswith("/private/files/") else self.file_url)

    def get_content(self):
        if permission(self, "read") is False:
            _unavailable()
        return super().get_content()


def guard_file_write(doc, method=None):
    from dinext_dms.folders import _before_change

    if doc.is_folder:
        return
    old = _before_change(doc, method)
    if old and permission(old, "write") is False:
        _unavailable()
    protected = old and scoped_attachment(old)
    if protected:
        if not cint(doc.is_private) or (
            doc.attached_to_doctype, doc.attached_to_name
        ) != (old.attached_to_doctype, old.attached_to_name):
            _unavailable()
        if doc.folder != old.folder and min(
            scope_access.folder_level(old.folder, frappe.session.user),
            scope_access.folder_level(doc.folder, frappe.session.user),
        ) < Access.FULL:
            _unavailable()
    elif scoped_attachment(doc, unresolved_marker=False):
        destination = scope(doc, frappe.session.user)
        if not cint(doc.is_private) or (destination is not None and destination < Access.FULL):
            _unavailable()


def guard_delete(doc, method=None):
    if permission(doc, "delete") is False:
        _unavailable()


def guard_rename(doc, method=None, *args):
    if not doc.is_folder and (permission(doc, "write") is False or (
        doc.get(scope_access.IS_DMS) and attachment_sources.find_registration(doc)
    )):
        _unavailable()


def guard_share(doc, method=None):
    if doc.share_doctype not in {"File", c.DOCUMENT, c.CATEGORY} or not doc.share_name:
        return
    user = frappe.session.user
    if doc.share_doctype == "File":
        if not frappe.db.exists("File", doc.share_name):
            return
        if scope(frappe.get_doc("File", doc.share_name), user) is None:
            return
    elif doc.share_doctype == c.DOCUMENT:
        if not frappe.db.get_value(c.DOCUMENT, doc.share_name, "category"):
            return
    frappe.throw(_("Protected document records cannot be shared."), frappe.PermissionError)


def _file_urls(path, *, thumbnail=False):
    field = "thumbnail_url" if thumbnail else "file_url"
    return frappe.get_all("File", filters={field: path}, fields=list(_FIELDS), limit_page_length=0)


def url_read_allowed(path):
    if not (path or "").startswith("/private/files/"):
        return True
    # Native URL resolution accepts any permitted row with the same URL.
    # Apply the DMS veto across aliases after Frappe authenticates the caller.
    for thumbnail in (False, True):
        for row in _file_urls(path, thumbnail=thumbnail):
            if permission(frappe.get_doc({"doctype": "File", **row}), "read") is False:
                return False
    return True


def public_original_conflict(file):
    from pathlib import Path

    url = file.file_url or ""
    if not url.startswith("/files/") or frappe.db.count("File", {"file_url": url}) != 1:
        return True
    private = Path(frappe.get_site_path("private", "files", url.rsplit("/", 1)[-1]))
    if private.exists():
        return True
    thumbnail = file.get("thumbnail_url") or ""
    return thumbnail.startswith("/files/") and (
        frappe.db.count("File", {"thumbnail_url": thumbnail}) > 1
        or bool(frappe.db.exists("File", {"file_url": thumbnail}))
    )


def protect_original(file):
    """Move one local source with the native rollback-aware File mechanism."""
    if file.is_private:
        return
    if not attachment_sources.local_attachment(file):
        _unavailable()
    if public_original_conflict(file):
        frappe.throw(_("This public file is shared by other records. Resolve the shared address before registering it."))
    old_url = file.file_url
    old_thumbnail = file.thumbnail_url or ""
    with checking_native_file(file.name):
        file.is_private = 1
        if old_thumbnail.startswith("/files/"):
            file.thumbnail_url = None
        file.save(ignore_permissions=True)
    if old_thumbnail.startswith("/files/"):
        from pathlib import Path

        root = Path(frappe.get_site_path("public", "files")).resolve()
        thumbnail_path = (root / old_thumbnail.removeprefix("/files/")).resolve()
        if thumbnail_path.is_relative_to(root) and thumbnail_path.is_file():
            frappe.db.after_commit.add(lambda: thumbnail_path.unlink(missing_ok=True))
    # The standard handler updates the original Attach field. Attachment
    # timeline entries use the same old URL and must stop publishing it.
    update_attachment_comments(file, old_url)


def update_attachment_comments(file, old_url):
    if not file.attached_to_doctype or not file.attached_to_name:
        return
    from urllib.parse import quote

    for row in frappe.get_all("Comment", filters={
        "reference_doctype": file.attached_to_doctype,
        "reference_name": file.attached_to_name, "comment_type": "Attachment",
    }, fields=["name", "content"], limit_page_length=0):
        content = row.content or ""
        updated = content.replace(quote(old_url, safe="/:"), quote(file.file_url, safe="/:"))
        if updated != content:
            frappe.db.set_value("Comment", row.name, "content", updated, update_modified=False)


def filter_attachment_rows(files):
    if not files:
        return files
    names = {row.get("name") for row in files if row.get("name")}
    originals = frappe.get_all("File", filters={"name": ("in", list(names))}, fields=list(_FIELDS),
                               limit_page_length=0) if names else []
    denied = {row.name for row in originals
              if permission(frappe.get_doc({"doctype": "File", **row}), "read") is False}
    return [row for row in files if row.get("name") not in denied]


def filter_docinfo(info):
    original = info.get("attachments") or []
    info["attachments"] = filtered = filter_attachment_rows(original)
    allowed = {row.get("name") for row in filtered}
    hidden = [row for row in original if row.get("name") not in allowed]
    if not hidden:
        return
    from urllib.parse import quote

    private_values = {value for row in hidden for value in (row.get("file_url"), row.get("file_name")) if value}
    needles = private_values | {quote(value, safe="/:") for value in private_values}
    for field in ("attachment_logs", "comments", "versions"):
        if field in info:
            info[field] = [row for row in info[field]
                           if not any(needle in frappe.as_json(row) for needle in needles)]


@frappe.whitelist()
def get_filtered_attachments(dt: str, dn: str | int, filters: str):
    from dinext_dms.link_permissions import _fallback
    from frappe.desk.form.load import get_filtered_attachments as native

    return filter_attachment_rows(_fallback(get_filtered_attachments, native)(dt=dt, dn=dn, filters=filters))


@frappe.whitelist()
def zip_files(files: str):
    import json

    from frappe.core.api.file import zip_files as native

    from dinext_dms.link_permissions import _fallback

    names = frappe.parse_json(files)
    if not isinstance(names, list):
        frappe.throw(_("Invalid files."))
    records = filter_attachment_rows([{"name": name} for name in names if isinstance(name, str)])
    return _fallback(zip_files, native)(json.dumps([row["name"] for row in records]))


def guard_standard_document(doc=None, ptype="read", user=None, **kwargs):
    if doc is None or doc.get(c.OWNER_FIELD):
        return None
    user = user or frappe.session.user
    level = scope_access.scope_level(doc.get("category"), doc.get("folder"), user)
    need = Access.READ if ptype in _READ_ACTIONS else Access.FULL
    return False if level < need else None


def document_query(user=None, **kwargs):
    if not frappe.db.has_column(c.DOCUMENT, "folder"):
        return ""
    rows = frappe.get_all(c.DOCUMENT, or_filters=[
        [c.DOCUMENT, "category", "is", "set"], [c.DOCUMENT, "folder", "is", "set"],
    ], fields=["name", "category", "folder", c.OWNER_FIELD], limit_page_length=0)
    user = user or frappe.session.user
    return _exclude(c.DOCUMENT, [row.name for row in rows
                                if guard_standard_document(row, "read", user) is False], user)


def guard_document_write(doc, method=None):
    if doc.get(c.OWNER_FIELD):
        return
    from dinext_dms.folders import _before_change

    old = _before_change(doc, method)
    if guard_standard_document(doc, "write") is False or (old and guard_standard_document(old, "write") is False):
        frappe.throw(_("You do not have access to this document."), frappe.PermissionError)

def filter_native_response(request, response):
    """Filter stock form payloads even when another Desk app supplies the endpoint."""
    import json

    if response.mimetype != "application/json" or response.is_streamed or response.direct_passthrough:
        return
    if not request.path.startswith("/api/") or response.status_code != 200:
        return
    payload = response.get_json(silent=True)
    if not isinstance(payload, dict):
        return
    changed = False
    hidden_urls = set()
    if isinstance(info := payload.get("docinfo"), dict) and info.get("attachments"):
        original = info["attachments"]
        filter_docinfo(info)
        if info["attachments"] != original:
            changed = True
            remaining = {row.get("name") for row in info["attachments"]}
            hidden_urls = {row.get("file_url") for row in original if row.get("name") not in remaining}
    records = payload.get("docs")
    if not isinstance(records, list):
        record = payload.get("data") or payload.get("message")
        records = [record] if isinstance(record, dict) else []
    for record in records:
        if not isinstance(record, dict) or not record.get("doctype") or not record.get("name"):
            continue
        if record["doctype"] == scope_access.FOLDER_ACCESS:
            response.status_code = 403
            response.set_data(json.dumps({"exc_type": "PermissionError"}))
            return
        if record["doctype"] == "File":
            if permission(frappe.get_doc({"doctype": "File", **record}), "read") is False:
                response.status_code = 403
                response.set_data(json.dumps({"exc_type": "PermissionError"}))
                return
            continue
        if not hidden_urls and "docinfo" in payload:
            continue
        fields = [df.fieldname for df in frappe.get_meta(record["doctype"]).fields
                  if df.fieldtype in {"Attach", "Attach Image"} and record.get(df.fieldname)]
        if fields and not hidden_urls:
            attached = frappe.get_all("File", filters={
                "attached_to_doctype": record["doctype"], "attached_to_name": record["name"],
                "file_url": ("in", [record[key] for key in fields]),
            }, fields=list(_FIELDS), limit_page_length=0)
            hidden_urls = {row.file_url for row in attached
                           if permission(frappe.get_doc({"doctype": "File", **row}), "read") is False}
        for key in fields:
            if record[key] in hidden_urls:
                record[key] = None
                changed = True
    if changed:
        response.set_data(frappe.as_json(payload))
