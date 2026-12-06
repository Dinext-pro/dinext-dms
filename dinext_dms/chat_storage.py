"""Keep managed conversations private in the native Document Management tables."""

from contextvars import ContextVar

import frappe
from document_management.frappe_document_management.doctype.document_chat_message.document_chat_message import (
    DocumentChatMessage,
)
from document_management.frappe_document_management.doctype.document_chat_session.document_chat_session import (
    DocumentChatSession,
)
from document_management.frappe_document_management.page.document_chat import document_chat as native
from frappe import _
from frappe.query_builder.functions import Count

from dinext_dms import constants as c

SESSION = "Document Chat Session"
MESSAGE = "Document Chat Message"
_MANAGED_INSERT = ContextVar("dinext_dms_chat_insert", default=None)


def session_provider(session):
    if session and frappe.get_meta(SESSION).has_field(c.OWNER_FIELD):
        return frappe.db.get_value(SESSION, session, c.OWNER_FIELD)
    return None


def _message_session(message):
    return frappe.db.get_value(MESSAGE, message, "session") if message else None


def _deny():
    frappe.throw(_("Conversation is unavailable."), frappe.PermissionError)


def insert_managed(doc):
    token = _MANAGED_INSERT.set(doc)
    try:
        return doc.insert(ignore_permissions=True)
    finally:
        _MANAGED_INSERT.reset(token)


def _protected(doc):
    if _MANAGED_INSERT.get() is doc:
        return False
    if doc.doctype == SESSION:
        return bool(doc.get(c.OWNER_FIELD) or session_provider(doc.get("name")))
    return bool(session_provider(doc.get("session")) or session_provider(_message_session(doc.get("name"))))


class _ProtectedChat:
    def has_permission(self, *args, **kwargs):
        return not _protected(self) and super().has_permission(*args, **kwargs)

    def validate(self):
        if _protected(self):
            _deny()

    def before_change(self):
        self.validate()

    def on_trash(self):
        self.validate()

    def before_rename(self, old, new, merge=False):
        self.validate()


class DinextChatSession(_ProtectedChat, DocumentChatSession):
    pass


class DinextChatMessage(_ProtectedChat, DocumentChatMessage):
    pass


def standalone_permission(doc, **kwargs):
    if doc and _protected(doc):
        return False
    return None


def standalone_query(user=None, doctype=None):
    if not frappe.get_meta(SESSION).has_field(c.OWNER_FIELD):
        return ""
    sessions = f"`tab{SESSION}`"
    standalone = f"COALESCE({sessions}.`{c.OWNER_FIELD}`, '') = ''"
    if doctype == SESSION:
        return standalone
    return (
        f"EXISTS (SELECT 1 FROM {sessions} "
        f"WHERE {sessions}.name = `tab{MESSAGE}`.session AND {standalone})"
    )


def record_provider(doctype, name):
    if doctype == SESSION:
        return session_provider(name)
    if doctype == MESSAGE:
        return session_provider(_message_session(name))
    return None


def guard_share(doc, method=None):
    if record_provider(doc.share_doctype, doc.share_name):
        _deny()


def count_managed_questions(user, since):
    message, session = frappe.qb.DocType(MESSAGE), frappe.qb.DocType(SESSION)
    return (
        frappe.qb.from_(message)
        .join(session)
        .on(session.name == message.session)
        .select(Count(message.name))
        .where(
            (session[c.OWNER_FIELD] == c.PROVIDER)
            & (message.owner == user)
            & (message.role == "user")
            & (message.creation >= since)
        )
    ).run()[0][0]


def _require_standalone(session):
    if session_provider(session):
        _deny()


def route_chat_upload_callback():
    # Upload callbacks resolve methods directly in Frappe v15.
    listing = f"{native.__name__}.list_sessions"
    if frappe.form_dict.get("method") == listing:
        frappe.form_dict["method"] = frappe.override_whitelisted_method(listing)


@frappe.whitelist()
def list_sessions():
    # The upstream listing uses get_all and therefore skips permission query hooks.
    filters = {"status": "Active", "user": frappe.session.user}
    if frappe.get_meta(SESSION).has_field(c.OWNER_FIELD):
        filters[c.OWNER_FIELD] = ("is", "not set")
    return frappe.get_all(
        SESSION, filters=filters,
        fields=["name", "title", "status", "filters_json", "last_message_at", "modified"],
        order_by="last_message_at desc, modified desc", limit_page_length=100,
    )


@frappe.whitelist()
def get_session(session: str, after_message: str | None = None):
    _require_standalone(session)
    # Upstream resolves the cursor by name without checking its conversation.
    if after_message and _message_session(after_message) != session:
        after_message = None
    return native.get_session(session, after_message=after_message)


@frappe.whitelist()
def get_message(message: str):
    _require_standalone(_message_session(message))
    return native.get_message(message)


@frappe.whitelist()
def ask_question(session: str, query: str):
    _require_standalone(session)
    return native.ask_question(session, query)


@frappe.whitelist()
def cancel_message(message: str):
    _require_standalone(_message_session(message))
    return native.cancel_message(message)


@frappe.whitelist()
def update_session_filters(session: str, filters=None):
    _require_standalone(session)
    return native.update_session_filters(session, filters)


@frappe.whitelist()
def rename_session(session: str, title: str):
    _require_standalone(session)
    return native.rename_session(session, title)


@frappe.whitelist()
def delete_session(session: str):
    _require_standalone(session)
    return native.delete_session(session)
