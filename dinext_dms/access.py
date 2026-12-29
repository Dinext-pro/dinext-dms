"""Read and action policy shared by the API and standard Frappe permissions."""

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from functools import lru_cache

import frappe
from frappe import _, permissions
from frappe.model import get_permitted_fields
from frappe.permissions import get_user_permissions
from frappe.utils import cint

from document_management.frappe_document_management.utils.document_access import get_user_departments, matches_access_rules

from dinext_dms import constants as c, scope_access
from dinext_dms.scope_access import Access, category_level
from dinext_dms.attachment_sources import origin_allowed
from dinext_dms.target_records import company_links, target_creation, target_meta

_CHECKING_TARGETS = ContextVar("dinext_dms_checking_targets", default=())
_CATALOG_TARGET_LOADER = ContextVar("dinext_dms_catalog_target_loader", default=None)
_GUEST_CARD_GRANT = ContextVar("dinext_dms_guest_card_grant", default=None)
_REQUIRE_PRIMARY_READ = ContextVar("dinext_dms_require_primary_read", default=False)
_DMS_SUBMIT_REVISION = ContextVar("dinext_dms_submit_revision", default=None)

REVISION_PRIMARY_FIELDS = (
    "primary_doctype", "primary_name", "primary_creation",
    "metadata_snapshot", "source_evidence", "source_attachment_key",
)
PROTECTED_DOCTYPES = (c.REVISION, c.REFERENCE, c.REVISION_TAG, scope_access.FOLDER_ACCESS)


def require_no_protected_shares(doctypes):
    if frappe.db.exists("DocShare", {"share_doctype": ("in", doctypes)}):
        frappe.throw(_("Remove existing shares for protected document records."), frappe.PermissionError)


def roles(user):
    return set(frappe.get_roles(user)) if user not in (None, "Guest") else set()


def can_import_attachments(user):
    return can_create_document(user) and (user == "Administrator" or c.REGISTRAR in roles(user))


@contextmanager
def permission_user(user):
    previous = frappe.session.user
    frappe.session.user = user
    try:
        yield
    finally:
        frappe.session.user = previous


def company_allowed(company, user):
    if not company or not frappe.db.exists("Company", company):
        return False
    if user == "Administrator":
        return True
    grants = [
        row
        for row in get_user_permissions(user).get("Company", [])
        if not row.get("applicable_for") or row["applicable_for"] in {c.DOCUMENT, c.REVISION}
    ]
    if grants:
        return any(row["doc"] == company for row in grants)
    with permission_user(user):
        return bool(frappe.has_permission("Company", "read", doc=company, user=user))


@contextmanager
def catalog_target_reads():
    """Reuse records during one catalog or card read. Check permissions on every use."""
    if _CATALOG_TARGET_LOADER.get() is not None:
        yield
        return

    @lru_cache(maxsize=64)
    def load(user, doctype, name):
        return frappe.get_doc(doctype, name)

    token = _CATALOG_TARGET_LOADER.set(load)
    try:
        yield
    finally:
        _CATALOG_TARGET_LOADER.reset(token)


def read_catalog_record(doctype, name, *, user=None):
    load = _CATALOG_TARGET_LOADER.get()
    return load(user or frappe.session.user, doctype, name) if load else frappe.get_doc(doctype, name)


def _target_record(doctype, name, *, user, creation=None):
    meta = target_meta(doctype)
    if not meta or not isinstance(name, str) or not name or (meta.issingle and name != doctype):
        return None
    try:
        with permission_user(user):
            target = read_catalog_record(doctype, name, user=user)
    except (frappe.DoesNotExistError, frappe.PermissionError, NotImplementedError):
        frappe.clear_last_message()
        return None
    created = target_creation(target)
    if target.doctype != doctype or target.name != name or not created:
        return None
    return target if creation is None or str(created) == str(creation) else None


def check_target(doctype, name, *, user, permission="read", creation=None):
    identity = (doctype, name)
    checking = _CHECKING_TARGETS.get()
    if identity in checking:
        return None
    token = _CHECKING_TARGETS.set((*checking, identity))
    try:
        target = _target_record(doctype, name, user=user, creation=creation)
        with permission_user(user):
            if target and target_permission(target, user, permission):
                return target
    except (frappe.DoesNotExistError, frappe.PermissionError, NotImplementedError):
        frappe.clear_last_message()
    finally:
        _CHECKING_TARGETS.reset(token)
    return None


def visible_primary_context(document, user):
    doctype, name = document.get(c.TARGET_DOCTYPE), document.get(c.TARGET_NAME)
    if doctype and check_target(doctype, name, user=user, creation=document.get(c.TARGET_CREATION)):
        return {"doctype": doctype, "name": name}
    return None


def target_permission(target, user, permission):
    if target.doctype == c.DOCUMENT and target.get(c.OWNER_FIELD) == c.PROVIDER:
        return document_allowed(target, user, "edit" if permission == "write" else "read")
    if target.doctype == c.REVISION and permission == "read":
        return revision_allowed(target, user)
    with permission_user(user):
        return bool(frappe.has_permission(target.doctype, permission, doc=target, user=user))


def target_company(target, *, disclose_to=None):
    return _configured_target_company(target, disclose_to=disclose_to)[0]


def _configured_target_company(target, *, disclose_to=None):
    from dinext_dms.link_rules import rule_for

    rule = rule_for(target.doctype)
    return target_company_mapping(target, rule.get("company_field_path") if rule else None, disclose_to=disclose_to)


def target_company_mapping(target, explicit=None, *, disclose_to=None):
    """Return the company and whether new links require a configured field path."""
    from dinext_dms.link_rules import company_field_path

    if target.doctype == "Company":
        return target.name, False
    if target.doctype == c.DOCUMENT and target.get(c.OWNER_FIELD) == c.PROVIDER:
        return _company_at(target, (target.meta.get_field(c.COMPANY),), disclose_to=disclose_to), False

    meta = target.meta
    if explicit and (fields := company_field_path(meta, explicit)):
        return _company_at(target, fields, disclose_to=disclose_to), False

    direct = company_links(meta)
    if not explicit and len(direct) <= 1:
        if direct and (company := _company_at(target, direct, disclose_to=disclose_to)):
            return company, False
        companies = {
            company
            for field in meta.get_link_fields()
            if field.options != "Company" and not field.is_virtual and target.get(field.fieldname)
            for linked in company_links(target_meta(field.options))
            if (company := _company_at(target, (field, linked), disclose_to=disclose_to))
        }
        if len(companies) <= 1:
            return next(iter(companies), None), False

    # Existing records may predate Company Field Path. Keep their former access check.
    for path in ("company", "project.company"):
        if (fields := company_field_path(meta, path)):
            if company := _company_at(target, fields, disclose_to=disclose_to):
                return company, True
    return None, True


def _company_at(target, fields, *, disclose_to=None):
    first, *rest = fields
    if not first:
        return None
    if disclose_to and first.fieldname not in get_permitted_fields(target.doctype, user=disclose_to, permission_type="read"):
        return None
    name = target.get(first.fieldname)
    if not rest or not name:
        return name or None
    company = rest[0].fieldname
    if disclose_to:
        linked = check_target(first.options, name, user=disclose_to)
        if not linked or company not in get_permitted_fields(linked.doctype, user=disclose_to, permission_type="read"):
            return None
        return linked.get(company)
    if frappe.get_meta(first.options).issingle:
        return frappe.db.get_single_value(first.options, company)
    return frappe.db.get_value(first.options, name, company)


def document_role_permission(user, right, document=None):
    """Evaluate Frappe's native rights without admitting raw provider rows."""
    if user == "Administrator":
        return True
    if not user or user == "Guest":
        return False
    is_owner = document is not None and (document.get("owner") or user) == user
    granted = permissions.get_role_permissions(c.DOCUMENT, user=user, is_owner=is_owner)
    if document is None:
        return bool(granted.get(right))
    owner_grants = granted.get("if_owner") or {}
    if not owner_grants.get(right, granted.get(right)):
        return False
    if not permissions.has_user_permission(document, user=user, ptype=right):
        return bool(is_owner and owner_grants.get(right))
    return True


def can_use_documents(user):
    return (user == "Administrator" or bool(roles(user).intersection(c.ROLES))) and document_role_permission(user, "read")


def can_create_document(user):
    return (
        (user == "Administrator" or c.EDITOR in roles(user))
        and document_role_permission(user, "read")
        and document_role_permission(user, "create")
    )


def category_allowed(name, user, user_roles):
    return category_level(name, user, user_roles) >= Access.READ


def _document_access_matches(document, user, user_roles):
    if cint(document.get("only_me")):
        return document.owner == user
    has_roles = any(row.role for row in document.get("roles_with_access") or ())
    has_departments = any(row.department for row in document.get("departments_with_access") or ())
    if not (has_roles or has_departments):
        return True
    _, allowed = matches_access_rules(document, user_roles, get_user_departments(user) if has_departments else set())
    return allowed


@contextmanager
def guest_card_grant(document, publisher):
    """The checked guest link replaces only the internal rule on this card."""
    token = _GUEST_CARD_GRANT.set((document, publisher))
    try:
        yield
    finally:
        _GUEST_CARD_GRANT.reset(token)


@contextmanager
def require_primary_record_read():
    """Keep the primary record's Read check for operations outside DMS card access."""
    token = _REQUIRE_PRIMARY_READ.set(True)
    try:
        yield
    finally:
        _REQUIRE_PRIMARY_READ.reset(token)


@contextmanager
def dms_submit_permissions(revision):
    """Check native rights for an exact revision being submitted through the DMS action."""
    token = _DMS_SUBMIT_REVISION.set((revision.name, frappe.session.user))
    try:
        yield
    finally:
        _DMS_SUBMIT_REVISION.reset(token)


def document_allowed(document, user, purpose="read", *, allow_deleted=False, revision=None):
    if (
        not user or user == "Guest" or document.get(c.OWNER_FIELD) != c.PROVIDER
        or (document.is_deleted and not allow_deleted)
    ):
        return False
    user_roles = roles(user)
    expected = {
        "read": set(c.ROLES),
        "edit": {c.EDITOR},
        "read_draft": {c.EDITOR},
        "create": {c.EDITOR},
        "register": {c.REGISTRAR},
        "approve": {c.APPROVER},
    }[purpose]
    if user != "Administrator" and not expected.intersection(user_roles):
        return False
    required = ("read",) + (
        ("write",) if purpose in {"edit", "read_draft"} else ("create",) if purpose == "create" else ()
    )
    if any(not document_role_permission(user, right, document) for right in required):
        return False
    minimum = Access.FULL if purpose in {"create", "edit", "register"} else Access.READ
    if revision is not None and revision.document != document.name:
        return False
    # A parent read is the first step in selecting a readable edition. The
    # projected File, card and catalog always check the selected edition too.
    location = (revision.get("folder") if revision is not None
                else document.get("folder") if minimum == Access.FULL else None)
    if not document.category or scope_access.scope_level(document.category, location, user, user_roles) < minimum:
        return False
    revision_category = revision.get("category") if revision is not None else None
    if revision_category and revision_category != document.category and category_level(
        revision_category, user, user_roles
    ) < minimum:
        return False
    guest_grant = purpose == "read" and _GUEST_CARD_GRANT.get() == (document.name, user)
    if user != "Administrator" and not guest_grant and not _document_access_matches(document, user, user_roles):
        return False
    company = document.get(c.COMPANY)
    if not company_allowed(company, user):
        return False
    doctype, name = document.get(c.TARGET_DOCTYPE), document.get(c.TARGET_NAME)
    if not doctype:
        return not name and origin_allowed(document, None, user)
    creation = document.get(c.TARGET_CREATION)
    # An old link without a saved identity still requires native Read.
    require_read = _REQUIRE_PRIMARY_READ.get() or not creation or not cint(
        frappe.get_cached_doc(c.SETTINGS).get(c.ALLOW_WITHOUT_PRIMARY_READ)
    )
    resolve = check_target if require_read else _target_record
    target = resolve(doctype, name, user=user, creation=creation)
    if not target:
        return False
    with permission_user(user):
        target_company_value, ambiguous = _configured_target_company(target)
        if target_company_value not in (None, company):
            return False
        if ambiguous and not require_read:
            # A legacy fallback can admit the original user with Read, but cannot grant new access.
            if not check_target(doctype, name, user=user, creation=creation):
                return False
            require_read = True
        return origin_allowed(document, target, user, require_target_read=require_read)


def revision_allowed(revision, user, *, parent=None):
    if parent and revision.document != parent.name:
        return False
    if user == "Administrator":
        return _revision_policy(revision, user, parent=parent)
    with permission_user(user):
        return bool(
            frappe.has_permission(c.REVISION, "read", doc=revision, user=user, ignore_share_permissions=True)
        )


def _revision_parent(document):
    try:
        return read_catalog_record(c.DOCUMENT, document)
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        return None


def revision_primary_is_visible(document, user):
    parent = _revision_parent(document) if isinstance(document, str) and document else None
    return parent is not None and (
        not parent.get(c.TARGET_DOCTYPE) or bool(visible_primary_context(parent, user))
    )


def _revision_policy(revision, user, *, parent=None):
    parent = parent or _revision_parent(revision.document)
    if not parent or not document_allowed(parent, user, revision=revision):
        return False
    from dinext_dms.revisions import was_published

    if was_published(revision):
        return True
    if user == "Administrator" or document_allowed(parent, user, "read_draft", revision=revision):
        return True
    if revision.get("publication_status") == c.AWAITING_EFFECTIVE_DATE:
        return False
    from dinext_dms.revisions import is_unsealed_draft

    if is_unsealed_draft(revision):
        if parent.get(c.WORKING) != revision.name or not document_allowed(parent, user, "register", revision=revision):
            return False
        from dinext_dms.approvals import approval_route

        with permission_user(user):
            try:
                return approval_route(parent, revision, validate=False) is None
            except frappe.ValidationError:
                frappe.clear_last_message()
                return False
    if revision.review_requested and revision.sealed_at:
        from dinext_dms.approvals import active_candidate, building_round_for, has_open_transition, is_outcome_review

        if is_outcome_review(revision):
            if building_round_for(revision.name):
                return active_candidate(revision, user)
            return has_open_transition(revision, user)
        if document_allowed(parent, user, "approve"):
            return active_candidate(revision, user)
    return bool(
        revision.sealed_at
        and (revision.get("publication_status") or revision.get("approval_outcome") or revision.workflow_state)
        in {c.REJECTED, c.WITHDRAWN}
        and document_allowed(parent, user, "approve")
        and frappe.db.exists(
            "Workflow Task",
            {
                "reference_doctype": c.REVISION,
                "reference_name": revision.name,
                "approver": user,
            },
        )
    )


def require_document(document, purpose="read", *, allow_deleted=False, revision=None):
    if not document_allowed(document, frappe.session.user, purpose, allow_deleted=allow_deleted, revision=revision):
        frappe.throw(_("You do not have access to this document."), frappe.PermissionError)


def require_revision(revision, *, parent=None):
    if not revision_allowed(revision, frappe.session.user, parent=parent):
        frappe.throw(_("You do not have access to this revision."), frappe.PermissionError)


def require_revision_edit(revision, *, parent=None):
    parent = parent or _revision_parent(revision.document)
    if not parent or not document_allowed(parent, frappe.session.user, "edit", revision=revision):
        frappe.throw(_("You do not have access to this revision."), frappe.PermissionError)
    require_revision(revision, parent=parent)


def revision_permission(doc=None, ptype="read", user=None, **kwargs):
    if doc is None:
        return None
    user = user or frappe.session.user
    if user == "Administrator":
        return None
    require_no_protected_shares((c.REVISION,))
    if ptype in {"share", "delete", "cancel", "amend"}:
        return False
    if ptype == "print":
        with require_primary_record_read():
            return _revision_policy(doc, user)
    if ptype in {"submit", "write"}:
        # Frappe checks write access after the workflow action has set the destination state in memory.
        # Authorize against the persisted source state; revision validation still checks the transition.
        from dinext_common.workflow_approval.scenarios.compat import is_authorized_finalization
        from dinext_dms.approvals import acknowledgment_actions, building_round_for
        from dinext_dms.revisions import is_unsealed_draft

        source = doc if doc.is_new() else frappe.get_doc(c.REVISION, doc.name)
        parent = _revision_parent(source.document)
        # Native writes can return working revision fields without a DMS projection.
        dms_operation = (
            _DMS_SUBMIT_REVISION.get() == (source.name, user)
            or building_round_for(source.name)
            or is_authorized_finalization(doc, user=user)
        )
        scope = nullcontext() if dms_operation else require_primary_record_read()
        with scope:
            if not _revision_policy(source, user, parent=parent):
                return False
            return (
                (parent.get(c.WORKING) == source.name and is_unsealed_draft(source)
                 and document_allowed(parent, user, "register", revision=source))
                or building_round_for(source.name)
                or document_allowed(parent, user, "edit", revision=source)
                or (dms_operation and document_allowed(parent, user, "approve", revision=source))
                or (
                    # Frappe checks submit permission also for a 1 → 1 update.
                    source.docstatus == 1
                    and bool(acknowledgment_actions(source, user, parent=parent))
                )
            )
    return _revision_policy(doc, user)


def revision_query(user=None, doctype=None):
    user = user or frappe.session.user
    if user == "Administrator":
        return ""
    require_no_protected_shares((c.REVISION,))
    allowed = []
    if roles(user).intersection(c.ROLES):
        # Filters on the native revision list can address raw context fields.
        with catalog_target_reads(), require_primary_record_read():
            parents = {}
            for name in frappe.get_all(c.REVISION, pluck="name"):
                record = frappe.get_doc(c.REVISION, name)
                if record.document not in parents:
                    parents[record.document] = _revision_parent(record.document)
                parent = parents[record.document]
                if parent and _revision_policy(record, user, parent=parent):
                    allowed.append(name)
    if not allowed:
        return "1=0"
    return frappe.qb.DocType(c.REVISION).name.isin(allowed).get_sql(with_namespace=True, quote_char="`")


def deny_internal(doc=None, ptype="read", user=None, **kwargs):
    if (user or frappe.session.user) == "Administrator":
        return None
    if doc is not None:
        require_no_protected_shares((doc.doctype,))
    return False


def hide_internal(user=None, doctype=None):
    if (user or frappe.session.user) == "Administrator":
        return ""
    require_no_protected_shares((doctype,))
    return "1=0"


def is_managed_name(name):
    return bool(
        name and frappe.get_meta(c.DOCUMENT).has_field(c.OWNER_FIELD)
        and frappe.db.get_value(c.DOCUMENT, name, c.OWNER_FIELD) == c.PROVIDER
    )


def validate_document_attachment(doc, method=None):
    from dinext_dms.versions import is_managed_version

    if (
        doc.attached_to_doctype == c.DOCUMENT and is_managed_name(doc.attached_to_name)
        or doc.attached_to_doctype == c.VERSION and is_managed_version(doc.attached_to_name)
    ):
        frappe.throw(_("Document is unavailable."), frappe.PermissionError)


def validate_native_share(doc, method=None):
    from dinext_dms.tag_links import is_managed_tag_link
    from dinext_dms.versions import is_managed_version

    if doc.share_doctype in PROTECTED_DOCTYPES or (
        doc.share_doctype == c.DOCUMENT and is_managed_name(doc.share_name)
    ) or (
        doc.share_doctype == "Document Saved View" and (doc.share_name or "").startswith("dinext-")
    ) or (
        doc.share_doctype == c.VERSION and is_managed_version(doc.share_name)
    ) or (
        doc.share_doctype == c.TAG_LINK and is_managed_tag_link(doc.share_name)
    ):
        frappe.throw(_("Protected document records cannot be shared."), frappe.PermissionError)
