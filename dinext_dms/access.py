"""Read and action policy shared by the API and standard Frappe permissions."""

from contextlib import contextmanager

import frappe
from document_management.managed import require_no_protected_shares
from frappe import _
from frappe.permissions import get_user_permissions
from frappe.utils import today

from dinext_dms import constants as c
from dinext_dms.attachment_sources import origin_allowed

PROTECTED_DOCTYPES = (c.REVISION, c.REFERENCE)


def roles(user):
    return set(frappe.get_roles(user)) if user not in (None, "Guest") else set()


def approval_session_allowed(*, for_update=False):
    actor = (frappe.session.data or {}).get("impersonated_by")
    if not actor:
        return True
    if "dinext_deputies" not in frappe.get_installed_apps():
        return False

    from dinext_common.workflow_approval.acting import current

    task_meta = frappe.get_meta("Workflow Task")
    date = today()
    return (
        current().performed_by == actor
        and actor != frappe.session.user
        and task_meta.has_field("performed_by")
        and task_meta.has_field("performed_as")
        and bool(frappe.get_cached_value("User", actor, "enabled"))
        and bool(frappe.db.get_value(
            "User Delegate",
            {
                "delegate": actor,
                "delegator": frappe.session.user,
                "from_date": ["<=", date],
                "to_date": [">=", date],
            },
            "name",
            for_update=for_update,
        ))
    )


def can_import_attachments(user):
    return user == "Administrator" or {c.EDITOR, c.REGISTRAR}.issubset(roles(user))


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


def check_target(doctype, name, *, user, permission="read", creation=None):
    if doctype not in c.TARGET_TYPES or not name or not frappe.db.exists("DocType", doctype):
        return None
    try:
        target = frappe.get_doc(doctype, name)
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        return None
    if creation is not None and str(target.creation) != str(creation):
        return None
    with permission_user(user):
        if not frappe.has_permission(doctype, permission, doc=target, user=user):
            return None
    return target


def target_company(target):
    if target.get("company"):
        return target.company
    if target.doctype == "Task" and target.get("project"):
        return frappe.db.get_value("Project", target.project, "company")
    return None


def allowed_category_mode(name, user, user_roles):
    if not name:
        return None
    category = frappe.get_cached_value(c.CATEGORY, name, [c.CATEGORY_MODE, "roles_with_access"])
    if not category:
        return None
    mode, allowed_roles = category
    if mode in c.MODES and (
        user == "Administrator" or any(row.role in user_roles for row in allowed_roles or ())
    ):
        return mode
    return None


def document_allowed(document, user, purpose="read"):
    if not user or user == "Guest" or not document.get(c.MANAGEMENT_MODE) or document.is_deleted:
        return False
    user_roles = roles(user)
    expected = {
        "read": set(c.ROLES),
        "edit": {c.EDITOR},
        "register": {c.REGISTRAR},
        "approve": {c.APPROVER},
    }[purpose]
    if user != "Administrator" and not expected.intersection(user_roles):
        return False
    if allowed_category_mode(document.category, user, user_roles) != document.get(c.MANAGEMENT_MODE):
        return False
    company = document.get(c.COMPANY)
    if not company_allowed(company, user):
        return False
    if not document.get(c.TARGET_DOCTYPE):
        return not document.get(c.TARGET_NAME) and origin_allowed(document, None, user)
    target = check_target(
        document.get(c.TARGET_DOCTYPE),
        document.get(c.TARGET_NAME),
        user=user,
        permission="write" if purpose == "edit" else "read",
        creation=document.get(c.TARGET_CREATION),
    )
    with permission_user(user):
        return bool(target and target_company(target) in (None, company) and origin_allowed(document, target, user))


def revision_allowed(revision, user, *, parent=None):
    if parent and revision.document != parent.name:
        return False
    if user == "Administrator":
        return _revision_policy(revision, user, parent=parent)
    with permission_user(user):
        return bool(
            frappe.has_permission(c.REVISION, "read", doc=revision, user=user, ignore_share_permissions=True)
        )


def _revision_policy(revision, user, *, parent=None):
    parent = parent or frappe.get_doc(c.DOCUMENT, revision.document)
    if not document_allowed(parent, user):
        return False
    if revision.workflow_state in {c.APPROVED, c.REGISTERED}:
        return True
    if user == "Administrator" or document_allowed(parent, user, "edit"):
        return True
    if revision.management_mode == c.ARCHIVE:
        return revision.workflow_state == c.DRAFT and document_allowed(parent, user, "register")
    if revision.review_requested and revision.sealed_at and document_allowed(parent, user, "approve"):
        from dinext_dms.approvals import active_candidate

        return active_candidate(revision, user)
    return bool(
        revision.sealed_at
        and revision.workflow_state in {c.REJECTED, c.WITHDRAWN}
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


def require_document(document, purpose="read"):
    if not document_allowed(document, frappe.session.user, purpose):
        frappe.throw(_("You do not have access to this document."), frappe.PermissionError)


def require_revision(revision, *, parent=None):
    if not revision_allowed(revision, frappe.session.user, parent=parent):
        frappe.throw(_("You do not have access to this revision."), frappe.PermissionError)


def revision_permission(doc=None, ptype="read", user=None, **kwargs):
    if doc is None:
        return None
    user = user or frappe.session.user
    if user == "Administrator":
        return None
    require_no_protected_shares((c.REVISION,))
    if ptype in {"share", "delete", "submit", "cancel", "amend"}:
        return False
    if ptype == "write":
        # Frappe checks write access after the workflow action has set the destination state in memory.
        # Authorize against the persisted source state; revision validation still checks the transition.
        source = doc if doc.is_new() else frappe.get_doc(c.REVISION, doc.name)
        parent = frappe.get_doc(c.DOCUMENT, source.document)
        return _revision_policy(source, user, parent=parent) and (
            document_allowed(parent, user, "edit") or document_allowed(parent, user, "approve")
        )
    return _revision_policy(doc, user)


def revision_query(user=None, doctype=None):
    user = user or frappe.session.user
    if user == "Administrator":
        return ""
    require_no_protected_shares((c.REVISION,))
    allowed = []
    if roles(user).intersection(c.ROLES):
        parents = {}
        for name in frappe.get_all(c.REVISION, pluck="name"):
            record = frappe.get_doc(c.REVISION, name)
            if record.document not in parents:
                parents[record.document] = frappe.get_doc(c.DOCUMENT, record.document)
            if _revision_policy(record, user, parent=parents[record.document]):
                allowed.append(name)
    if not allowed:
        return "1=0"
    return frappe.qb.DocType(c.REVISION).name.isin(allowed).get_sql(with_namespace=True, quote_char="`")


def deny_reference(doc=None, ptype="read", user=None, **kwargs):
    if (user or frappe.session.user) == "Administrator":
        return None
    require_no_protected_shares((c.REFERENCE,))
    return False


def hide_references(user=None, doctype=None):
    if (user or frappe.session.user) == "Administrator":
        return ""
    require_no_protected_shares((c.REFERENCE,))
    return "1=0"


def validate_native_share(doc, method=None):
    if doc.share_doctype in PROTECTED_DOCTYPES:
        frappe.throw(_("Protected document records cannot be shared."), frappe.PermissionError)
