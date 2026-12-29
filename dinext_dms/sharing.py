"""Issue and resolve revision-bound guest links through Document Share Link."""

import secrets
import shutil
import subprocess
from contextvars import ContextVar
from pathlib import Path, PurePath
from tempfile import TemporaryDirectory
from typing import cast

import frappe
from frappe import _
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.utils import add_days, cint, now_datetime
from pypika.terms import ExistsCriterion

from document_management.frappe_document_management.utils.document_sharing import _share_url, _token_hash, share_controls
from dinext_dms import constants as c
from dinext_dms.access import (
    document_allowed, guest_card_grant, is_managed_name, permission_user,
    require_primary_record_read, revision_allowed, roles,
)
from dinext_dms.models import (
    CreateShareLinkFormInput,
    CreateShareLinkResponse,
    DocumentFormInput,
    RevokeShareLinkResponse,
    ShareLinkFormInput,
    ShareLinkResponse,
)
from dinext_dms.storage import read_blob, remove_blob, version_for, write_blob
from dinext_dms.versions import attachment_url, version_filters

DOCTYPE = "Document Share Link"
PUBLISHER = "Dinext DMS External Publisher"
ENABLED_CONFIG = "dinext_dms_guest_sharing_enabled"
CATEGORY_POLICY = "custom_dinext_guest_sharing"
REVISION_FIELD = "custom_dinext_revision"
SHA_FIELD = "custom_dinext_sha256"
PREVIEW_SHA_FIELD = "custom_dinext_preview_sha256"
_PDF_RENDERER_CONFIG = "dinext_dms_pdftocairo"
_PDF_RENDER_MAX_SIZE = 100 * 1024 * 1024
_PDF_RENDER_TIMEOUT = 20
PREVIEW = "Searchable PDF"
ORIGINAL = "Original"
_LINK_INSERT = ContextVar("dinext_dms_guest_link_insert", default=False)


def configure():
    if not frappe.db.exists("Role", PUBLISHER):
        frappe.get_doc({"doctype": "Role", "role_name": PUBLISHER, "desk_access": 1}).insert(
            ignore_permissions=True
        )
    private = {"hidden": 1, "read_only": 1, "no_copy": 1}
    create_custom_fields(
        {
            c.CATEGORY: [{
                "fieldname": CATEGORY_POLICY,
                "label": "Allow Dinext External Links",
                "fieldtype": "Check",
                "default": "0",
                "no_copy": 1,
                "insert_after": "roles_with_access",
            }],
            DOCTYPE: [
                dict(private, fieldname=REVISION_FIELD, label="Dinext Revision", fieldtype="Link",
                     options=c.REVISION, insert_after="document"),
                dict(private, fieldname=SHA_FIELD, label="Original SHA-256", fieldtype="Data",
                     insert_after=REVISION_FIELD),
                dict(private, fieldname=PREVIEW_SHA_FIELD, label="Preview SHA-256", fieldtype="Data",
                     insert_after=SHA_FIELD),
            ],
        },
        update=True,
    )


def _denied():
    frappe.throw(_("External document link is unavailable."), frappe.PermissionError)


def _can_manage(parent, user):
    if user in (None, "Guest") or not frappe.db.get_value("User", user, "enabled"):
        return False
    with permission_user(user), require_primary_record_read():
        from dinext_dms.scope_access import Access, scope_level

        return (PUBLISHER in roles(user) and document_allowed(parent, user)
                and scope_level(parent.category, parent.get("folder"), user) == Access.FULL)


def _eligible_revision(parent, user, revision_name=None):
    if (
        not cint(frappe.conf.get(ENABLED_CONFIG))
        or not _can_manage(parent, user)
        or not cint(frappe.db.get_value(c.CATEGORY, parent.category, CATEGORY_POLICY))
    ):
        return None
    current = parent.get(c.EFFECTIVE)
    if not current or (revision_name is not None and current != revision_name):
        return None
    try:
        revision = frappe.get_doc(c.REVISION, current)
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        return None
    from dinext_dms.revisions import is_published_revision

    from dinext_dms.scope_access import Access, scope_level

    if not revision.sealed_at or not is_published_revision(revision) or scope_level(
        revision.category, revision.folder, user
    ) < Access.FULL:
        return None
    with permission_user(user), require_primary_record_read():
        return revision if revision_allowed(revision, user, parent=parent) else None


def can_share(parent, revision=None):
    if isinstance(parent, str):
        parent = frappe.get_doc(c.DOCUMENT, parent)
    return bool(_eligible_revision(parent, frappe.session.user, getattr(revision, "name", revision)))


def _checked_version(revision, *, for_update=False):
    version = version_for(revision.document, revision.source_version_id, for_update=for_update)
    if version.file_checksum != revision.original_sha256 or version.original_id != revision.original_file:
        _denied()
    return version


def _original_bytes(version):
    content = read_blob(version.name, "original", version.file_checksum, expected_size=version.file_size)
    if len(content) != version.file_size:
        _denied()
    return content


def _is_pdf(filename):
    return PurePath(filename).suffix.lower() == ".pdf"


def _preview_bytes(version, checksum, original):
    if checksum == version.file_checksum and _is_pdf(version.file_name):
        content = original
    elif checksum == version.preview_checksum:
        content = read_blob(version.name, "preview", checksum)
    else:
        _denied()
    if not content.startswith(b"%PDF-"):
        _denied()
    return content


def _render_guest_pdf(original):
    renderer = frappe.conf.get(_PDF_RENDERER_CONFIG) or shutil.which("pdftocairo")
    limiter = shutil.which("prlimit")
    if not renderer or not limiter:
        return None
    with TemporaryDirectory(prefix="dinext-dms-guest-pdf-") as directory:
        source = Path(directory, "original.pdf")
        output = Path(directory, "preview.pdf")
        try:
            source.write_bytes(original)
            subprocess.run(
                [limiter, f"--fsize={_PDF_RENDER_MAX_SIZE}", "--", renderer, "-pdf", str(source), str(output)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=_PDF_RENDER_TIMEOUT,
            )
            with output.open("rb") as stream:
                preview = stream.read(_PDF_RENDER_MAX_SIZE + 1)
        except (OSError, subprocess.SubprocessError):
            return None
    if len(preview) <= _PDF_RENDER_MAX_SIZE and preview.startswith(b"%PDF-") and preview != original:
        return preview
    return None


def _persist_rendered_preview(version, original):
    if version.preview_status != "Completed" or not _is_pdf(version.file_name):
        return None
    content = _render_guest_pdf(original)
    if content is None:
        return None
    checksum = write_blob(version.name, "preview", content)
    frappe.db.after_rollback.add(lambda: remove_blob(version.name, "preview", checksum))
    frappe.db.set_value(c.VERSION, version_filters(name=version.name), {
        "preview_checksum": checksum,
        "preview_attachment": attachment_url(version.name, "preview"),
    })
    version.preview_checksum = checksum
    return checksum


def _audit(parent, name, *, revoked=False):
    message = _("External link {0} revoked.") if revoked else _("External link {0} created.")
    parent.add_comment("Info", message.format(name))


@frappe.whitelist(methods=["POST"])
def create_share_link(
    document, expiration_days=7, file_version=PREVIEW, hide_download_button=None, revision=None,
    max_views=0, passcode=None,
) -> CreateShareLinkResponse:
    """Issue an external link for the current effective revision."""
    form_input: CreateShareLinkFormInput = {
        "document": document, "expiration_days": expiration_days, "file_version": file_version,
        "hide_download_button": hide_download_button, "revision": revision, "max_views": max_views,
        "passcode": passcode,
    }
    parent = frappe.get_doc(c.DOCUMENT, form_input["document"], for_update=True)
    creator = frappe.session.user
    sealed = _eligible_revision(parent, creator, form_input.get("revision"))
    if not sealed:
        _denied()
    try:
        days = int(form_input.get("expiration_days", 7))
    except (ValueError, TypeError):
        days = 0
    if not 1 <= days <= 365:
        frappe.throw(_("Expiration days must be between 1 and 365."))
    file_version = form_input.get("file_version", PREVIEW)
    if file_version not in (PREVIEW, ORIGINAL):
        frappe.throw(_("Invalid shared file version."))

    controls = share_controls(form_input.get("max_views"), form_input.get("passcode"))
    version = _checked_version(sealed, for_update=True)
    original = _original_bytes(version)
    original_allowed = file_version == ORIGINAL and not cint(form_input.get("hide_download_button"))
    preview_sha = version.preview_checksum
    if not original_allowed and preview_sha in (None, "", version.file_checksum):
        preview_sha = _persist_rendered_preview(version, original)
    elif original_allowed and not preview_sha and _is_pdf(version.file_name) and original.startswith(b"%PDF-"):
        preview_sha = version.file_checksum
    if preview_sha:
        _preview_bytes(version, preview_sha, original)
    elif not original_allowed:
        frappe.throw(_("The PDF preview is not ready."))

    token = secrets.token_urlsafe(36)
    link = frappe.get_doc({
        **controls,
        "doctype": DOCTYPE,
        "document": parent.name,
        "owner": creator,
        "token_hash": _token_hash(token),
        "expires_at": add_days(now_datetime(), days),
        "file_version": file_version,
        "hide_download_button": int(not original_allowed),
        "enabled": 1,
        REVISION_FIELD: sealed.name,
        SHA_FIELD: sealed.original_sha256,
        PREVIEW_SHA_FIELD: preview_sha,
    })
    write = _LINK_INSERT.set(True)
    try:
        link.insert(ignore_permissions=True, ignore_links=True)
    finally:
        _LINK_INSERT.reset(write)
    _audit(parent, link.name)
    response: CreateShareLinkResponse = {
        "name": link.name,
        "url": _share_url(token),
        "expires_at": link.expires_at,
        "max_views": controls["max_views"],
        "has_passcode": bool(controls.get("passcode_hash")),
    }
    return cast(CreateShareLinkResponse, frappe._dict(response))


@frappe.whitelist(methods=["GET", "POST"])
def get_share_links(document) -> list[ShareLinkResponse]:
    """List the current user's manageable external links for a document."""
    form_input: DocumentFormInput = {"document": document}
    parent = frappe.get_doc(c.DOCUMENT, form_input["document"])
    if not _can_manage(parent, frappe.session.user):
        _denied()
    rows = frappe.get_all(
        DOCTYPE,
        filters={"document": parent.name, REVISION_FIELD: ["is", "set"]},
        fields=["name", "expires_at", "file_version", "hide_download_button", "enabled", "creation", "owner",
                REVISION_FIELD, "access_count", "max_views", "last_accessed_at", "passcode_hash"],
        order_by="creation desc",
    )
    for row in rows:
        row["has_passcode"] = bool(row.pop("passcode_hash", None))
    return cast(list[ShareLinkResponse], rows)


@frappe.whitelist(methods=["POST"])
def revoke_share_link(name) -> RevokeShareLinkResponse:
    """Disable an external link to a managed revision."""
    form_input: ShareLinkFormInput = {"name": name}
    name = form_input["name"]
    parent_name = frappe.db.get_value(DOCTYPE, name, "document")
    if not parent_name:
        _denied()
    parent = frappe.get_doc(c.DOCUMENT, parent_name, for_update=True)
    if not _can_manage(parent, frappe.session.user):
        _denied()
    link = frappe.get_doc(DOCTYPE, name, for_update=True)
    if link.document != parent.name or not link.get(REVISION_FIELD):
        _denied()
    if link.enabled:
        frappe.db.set_value(DOCTYPE, name, "enabled", 0)
        _audit(parent, name, revoked=True)
    return {"name": name, "enabled": 0}


def revoke_for_trash(parent):
    """Called by trash after locking the parent document."""
    for name in frappe.get_all(DOCTYPE, filters={"document": parent.name, "enabled": 1}, pluck="name"):
        frappe.db.set_value(DOCTYPE, name, "enabled", 0)
        _audit(parent, name, revoked=True)


def resolve_guest_share(link, document, download):
    """Resolve a token-authenticated native link for a page or file response."""
    if not link.get(REVISION_FIELD) or not link.get(SHA_FIELD):
        _denied()
    with guest_card_grant(document.name, link.owner):
        revision = _eligible_revision(document, link.owner, link.get(REVISION_FIELD))
    if not revision or revision.original_sha256 != link.get(SHA_FIELD):
        _denied()

    original_allowed = link.file_version == ORIGINAL and not cint(link.hide_download_button)
    if link.file_version not in (PREVIEW, ORIGINAL) or (download is True and not original_allowed):
        _denied()
    preview_sha = link.get(PREVIEW_SHA_FIELD)
    if not original_allowed and (not preview_sha or preview_sha == revision.original_sha256):
        _denied()
    if download is False and not preview_sha:
        _denied()

    try:
        version = _checked_version(revision)
        original = _original_bytes(version)
        preview = _preview_bytes(version, preview_sha, original) if preview_sha else None
    except (frappe.DoesNotExistError, frappe.ValidationError, OSError):
        frappe.clear_last_message()
        _denied()

    result = {
        "title": revision.title,
        "filename": f"{PurePath(version.file_name).stem}.pdf" if preview else version.file_name,
        "kind": "pdf" if preview else "download",
        "show_download_button": original_allowed,
    }
    if download is True:
        result.update(filename=version.file_name, content=original, content_type="application/octet-stream")
    elif download is False:
        result.update(content=preview, content_type="application/pdf")
    return result


def _is_managed_link(link):
    return bool(link and (link.get(REVISION_FIELD) or is_managed_name(link.document)))


def _managed_link_condition(link):
    pinned = None
    if frappe.get_meta(DOCTYPE).has_field(REVISION_FIELD):
        revision = link[REVISION_FIELD]
        pinned = revision.isnotnull() & (revision != "")
    if not frappe.get_meta(c.DOCUMENT).has_field(c.OWNER_FIELD):
        return pinned
    parent = frappe.qb.DocType(c.DOCUMENT)
    managed = ExistsCriterion(
        frappe.qb.from_(parent).select(parent.name).where(
            (parent.name == link.document) & (parent[c.OWNER_FIELD] == c.PROVIDER)
        )
    )
    return (pinned | managed) if pinned is not None else managed


def _require_no_legacy_shares():
    # Stock Frappe can apply a DocShare grant after controller permissions.
    link = frappe.qb.DocType(DOCTYPE)
    managed = _managed_link_condition(link)
    if managed is None:
        return
    grant = frappe.qb.DocType("DocShare")
    if (
        frappe.qb.from_(grant)
        .join(link).on(grant.share_name == link.name)
        .select(grant.name)
        .where((grant.share_doctype == DOCTYPE) & managed)
        .limit(1)
        .run()
    ):
        _denied()


def share_link_permission(doc=None, ptype="read", user=None, **kwargs):
    if _is_managed_link(doc) and (user or frappe.session.user) != "Administrator":
        _require_no_legacy_shares()
        return False
    return None


def share_link_query(user=None, doctype=None):
    if (user or frappe.session.user) == "Administrator":
        return ""
    _require_no_legacy_shares()
    managed = _managed_link_condition(frappe.qb.DocType(DOCTYPE))
    if managed is None:
        return ""
    condition = managed.get_sql(with_namespace=True, subquery=True, quote_char="`")
    return f"NOT ({condition})"


def guard_share_link(doc, method=None, *args, **kwargs):
    if method == "validate" and doc.is_new() and _LINK_INSERT.get():
        return
    if _is_managed_link(doc) or _is_managed_link(doc.get_doc_before_save()):
        _denied()


def guard_native_share(doc, method=None):
    if doc.share_doctype != DOCTYPE or not doc.share_name:
        return
    values = ["document"]
    if frappe.get_meta(DOCTYPE).has_field(REVISION_FIELD):
        values.append(REVISION_FIELD)
    link = frappe.db.get_value(DOCTYPE, doc.share_name, values, as_dict=True)
    if _is_managed_link(link):
        _denied()


def guard_category_policy(doc, method=None):
    previous = doc.get_doc_before_save()
    if (
        cint(doc.get(CATEGORY_POLICY)) != cint(previous.get(CATEGORY_POLICY) if previous else 0)
        and "System Manager" not in roles(frappe.session.user)
    ):
        _denied()
