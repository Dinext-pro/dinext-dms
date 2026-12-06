"""Read-only Document Chat for exact Dinext revisions, using the native page and RAG models."""

import json

import frappe
from document_management.frappe_document_management.rag import service
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime
from frappe.utils.password import decrypt, encrypt

from dinext_dms import constants as c
from dinext_dms import semantic
from dinext_dms.access import roles
from dinext_dms.catalog import parse_related_records, related_records_allowed
from dinext_dms.chat_storage import MESSAGE, SESSION, count_managed_questions, insert_managed, session_provider
from dinext_dms.rag_config import complete, get_chat_config
from dinext_dms.search_models import (
    AskQuestionFormInput,
    AskQuestionResponse,
    ChatMessageFormInput,
    ChatMessageResponse,
    ChatSessionFormInput,
    ChatSessionResponse,
    ChatSessionSummary,
    DeleteChatResponse,
    OpenChatFormInput,
    OpenChatResponse,
    RenameChatFormInput,
    RenameChatResponse,
)

ACTIVE = ("Queued", "Processing")


def _user():
    user = frappe.session.user
    if user != "Administrator" and not roles(user).intersection(c.ROLES):
        frappe.throw(_("Document chat is unavailable."), frappe.PermissionError)
    return user


def _private(value):
    return encrypt(json.dumps(value, ensure_ascii=False))


def _read(value):
    return json.loads(decrypt(value))


def _owned(session, *, lock=False):
    user = _user()
    row = frappe.db.get_value(
        SESSION, {"name": session, "user": user, c.OWNER_FIELD: c.PROVIDER},
        ["name", "filters_json", "modified"], as_dict=True, for_update=lock,
    )
    if not row:
        frappe.throw(_("Conversation is unavailable."), frappe.PermissionError)
    return row


def _live_pin(pinned, physical=None):
    current = semantic.binding(pinned["document"], pinned["revision"], effective=False, physical_folders=physical)
    return current if current and current["sha"] == pinned["sha"] else None


def _session_view(doc, physical=None) -> ChatSessionSummary | None:
    scope = _read(doc.filters_json)
    pinned = scope.get("pinned")
    filters = scope["filters"].copy()
    if physical is None:
        physical = semantic.folder_scope(filters)
    if physical == set():
        return None
    if pinned:
        if not _live_pin(pinned, physical):
            return None
        filters["revision"] = pinned["revision"]
    if not related_records_allowed(parse_related_records(filters), frappe.session.user):
        return None
    title = _("New conversation")
    if scope.get("title") and all(semantic.readable(src, physical) for src in scope["title_sources"]):
        title = scope["title"]
    elif scope.get("title_question"):
        first = frappe.db.get_value(MESSAGE, {"name": scope["title_question"], "session": doc.name}, "content")
        if first:
            body = _read(first)
            if all(semantic.readable(src, physical) for src in body["sources"]):
                title = body["text"][:80]
    filters.pop("folder_creation", None)
    return {"name": doc.name, "title": title, "filters_json": json.dumps(filters),
            "last_message_at": doc.modified}


def _visible_session(doc, physical=None) -> ChatSessionSummary:
    view = _session_view(doc, physical)
    if view is None:
        frappe.throw(_("Conversation is unavailable."), frappe.PermissionError)
    return view


@frappe.whitelist(methods=["POST"])
def open_session(document: str | None = None, revision: str | None = None, filters=None) -> OpenChatResponse:
    """Open a conversation for a document revision or filtered catalog."""
    form_input: OpenChatFormInput = {"document": document, "revision": revision, "filters": filters}
    _user()
    filters = semantic.parse_filters(form_input.get("filters"), include_query=True)
    physical = semantic.folder_scope(filters, remember=True)
    if physical == set() or not related_records_allowed(filters["related_records"], frappe.session.user):
        frappe.throw(_("Conversation is unavailable."), frappe.PermissionError)
    pinned = None
    document, revision = form_input.get("document"), form_input.get("revision")
    if document or revision:
        if not document or not revision:
            frappe.throw(_("Select a document and its revision."))
        pinned = semantic.binding(document, revision, effective=False, physical_folders=physical)
        if not pinned:
            frappe.throw(_("Document revision is unavailable."), frappe.PermissionError)
    doc = insert_managed(frappe.get_doc({
        "doctype": SESSION, c.OWNER_FIELD: c.PROVIDER, "user": frappe.session.user,
        "title": _("New conversation"), "status": "Active", "last_message_at": now_datetime(),
        "filters_json": _private({"filters": filters, "pinned": pinned}),
    }))
    return {"session": doc.name, "name": doc.name, "route": ["document-chat", "dinext", doc.name]}


@frappe.whitelist()
def list_sessions() -> list[ChatSessionSummary]:
    """List the user's currently readable conversations."""
    rows = frappe.get_all(
        SESSION, filters={"user": _user(), c.OWNER_FIELD: c.PROVIDER},
        fields=["name", "modified", "filters_json"], order_by="modified desc", limit_page_length=100,
    )
    return [view for row in rows if (view := _session_view(row))]


def _view(row, physical=None) -> ChatMessageResponse | None:
    result: ChatMessageResponse = {"name": row.name, "role": row.role, "status": row.status, "content": "", "references": []}
    if row.status == "Failed":
        result["error_message"] = _("Generation failed. Check the configured model.")
    if row.status != "Completed":
        return result
    body = _read(row.content)
    if not all(semantic.readable(source, physical) for source in body["sources"]):
        return None
    return {**result, "content": body["text"], "references": body.get("references", [])}


def _rows(session, *, limit, descending=False):
    return frappe.get_all(MESSAGE, filters={"session": session}, fields=["name", "role", "status", "content"],
                          order_by="creation desc, name desc" if descending else "creation asc, name asc",
                          limit_page_length=limit)


@frappe.whitelist()
def get_session(session: str) -> ChatSessionResponse:
    """Read a conversation and its messages that are still visible."""
    form_input: ChatSessionFormInput = {"session": session}
    doc = _owned(form_input["session"])
    physical = semantic.folder_scope(_read(doc.filters_json)["filters"])
    return {"session": _visible_session(doc, physical),
            "messages": [view for row in reversed(_rows(form_input["session"], limit=500, descending=True)) if (view := _view(row, physical))]}


@frappe.whitelist()
def get_message(message: str) -> ChatMessageResponse:
    """Read the current status and visible contents of a chat message."""
    form_input: ChatMessageFormInput = {"message": message}
    row = frappe.db.get_value(
        MESSAGE, form_input["message"], ["name", "session", "role", "status", "content"], as_dict=True,
    )
    if not row:
        frappe.throw(_("Message is unavailable."), frappe.PermissionError)
    doc = _owned(row.session)
    physical = semantic.folder_scope(_read(doc.filters_json)["filters"])
    _visible_session(doc, physical)
    # The native poller can clear a previously visible message after revocation.
    return _view(row, physical) or {"name": row.name, "role": row.role, "status": "Cancelled", "content": "", "references": []}


def _active(session):
    return frappe.db.get_value(MESSAGE, {"session": session, "status": ["in", ACTIVE]}, ["name", "modified"], as_dict=True)


def _insert(session, role, status, payload=None):
    return insert_managed(frappe.get_doc({
        "doctype": MESSAGE, "session": session, "role": role, "status": status,
        "content": _private(payload) if payload else None,
        "completed_at": now_datetime() if status == "Completed" else None,
    }))


@frappe.whitelist(methods=["POST"])
def ask_question(session: str, query: str) -> AskQuestionResponse:
    """Queue an answer to a question in the user's conversation."""
    form_input: AskQuestionFormInput = {"session": session, "query": query}
    user = _user()
    session = form_input["session"]
    doc = _owned(session, lock=True)
    query = (form_input["query"] or "").strip()
    if not query or len(query) > 4000:
        frappe.throw(_("Enter a question of up to 4000 characters."))
    config = get_chat_config()
    count = count_managed_questions(user, add_to_date(now_datetime(), minutes=-1))
    if count >= config.rate_limit:
        frappe.throw(_("Too many questions. Try again in a minute."))
    active = _active(session)
    timeout = max(config.timeout * 3 + 120, 900)
    if active:
        if get_datetime(active.modified) >= add_to_date(now_datetime(), seconds=-timeout):
            frappe.throw(_("A response is already being generated."))
        _finish(active.name, "Failed")
    scope = _read(doc.filters_json)
    physical = semantic.folder_scope(scope["filters"])
    _visible_session(doc, physical)
    previous_sources = _history(session, None, physical)[1]
    if scope.get("pinned"):
        pinned = _live_pin(scope["pinned"], physical)
        if not pinned:
            frappe.throw(_("Document revision is unavailable."), frappe.PermissionError)
        previous_sources.append(pinned)
    question = _insert(session, "user", "Completed", {"text": query, "sources": _sources(previous_sources)})
    answer = _insert(session, "assistant", "Queued")
    scope.setdefault("title_question", question.name)
    frappe.db.set_value(SESSION, session, {"filters_json": _private(scope), "last_message_at": now_datetime()})
    frappe.enqueue("dinext_dms.chat.generate_answer", queue="long", timeout=timeout, message=answer.name,
                   question_message=question.name, user=user, enqueue_after_commit=True)
    return {"session": session, "user_message": question.name, "message": answer.name}


def _sources(rows):
    unique = {}
    for item in rows:
        fields = ("document", "revision", "sha", "effective")
        if "text_snapshot" in item:
            fields += ("text_snapshot",)
        source = {field: item[field] for field in fields}
        unique[tuple(source.values())] = source
    return list(unique.values())


def _history(session, question_message, physical=None):
    history, sources = [], []
    for row in reversed(_rows(session, limit=8, descending=True)):
        if row.name == question_message or row.status != "Completed" or not row.content:
            continue
        body = _read(row.content)
        if all(semantic.readable(source, physical) for source in body["sources"]):
            history.append(frappe._dict(role=row.role, content=body["text"]))
            sources.extend(body["sources"])
    return history, sources


def _fresh(user):
    # A long-running worker must observe commits made during retrieval and generation.
    frappe.db.commit()
    frappe.set_user(user)


def generate_answer(message, question_message, user):
    frappe.set_user(user)
    try:
        row = frappe.get_doc(MESSAGE, message, for_update=True)
        doc = _owned(row.session)
        if row.status != "Queued" or row.role != "assistant":
            return
        question = frappe.get_doc(MESSAGE, question_message)
        if question.session != doc.name or question.role != "user":
            return
        frappe.db.set_value(MESSAGE, message, {"status": "Processing", "started_at": now_datetime()})
        _fresh(user)
        config = get_chat_config()
        body = _read(question.content)
        scope = _read(doc.filters_json)
        physical = semantic.folder_scope(scope["filters"])
        if physical == set() or not all(semantic.readable(source, physical) for source in body["sources"]):
            _finish(message, "Cancelled")
            return
        query = body["text"]
        limit = min(config.top_k, max(1, (config.context_size - 1500) // config.chunk_size))
        pinned = _live_pin(scope["pinned"], physical) if scope["pinned"] else None
        if scope["pinned"] and not pinned:
            _finish(message, "Cancelled")
            return
        chunks = []
        if semantic.configured():
            chunks = semantic.retrieve(query, scope["filters"], pinned=pinned, limit=limit,
                                       question_sources=body["sources"])
        if not chunks:
            chunks = semantic.retrieve_text(query, scope["filters"], config, pinned=pinned, limit=limit)
        _fresh(user)
        history, previous_sources = _history(doc.name, question_message, semantic.folder_scope(scope["filters"]))
        sources = _sources([*body["sources"], *previous_sources, *chunks])
        # A question/title can quote a document, just like the answer.
        frappe.db.set_value(MESSAGE, question_message, "content", _private({"text": query, "sources": sources}))
        references = [semantic.reference(chunk) for chunk in chunks]

        def authorize_generation():
            _fresh(user)
            current_folders = semantic.folder_scope(scope["filters"])
            if (not _session_view(_owned(doc.name), current_folders)
                    or not all(semantic.readable(source, current_folders) for source in sources)
                    or frappe.db.get_value(MESSAGE, message, "status") != "Processing"):
                raise frappe.PermissionError

        authorize_generation()
        if chunks:
            evidence = "\n\n".join(
                f"[SOURCE {n}] {chunk['title']} ({chunk['revision']})\n{chunk['content']}"
                for n, chunk in enumerate(chunks, 1)
            )
            messages = [{"role": "system", "content": service.SYSTEM_PROMPT}, *service._history_messages(history),
                        {"role": "user", "content": f"Evidence:\n{evidence}\n\nQuestion:\n{query}\nAnswer in the user's language."}]
            answer = complete(messages, config, before_send=authorize_generation)
            citations = [references[i - 1] for i in service._cited_reference_indexes(answer, len(references))]
        else:
            answer = _("The available documents contain no evidence for this question.")
            citations = []
        _fresh(user)
        physical = semantic.folder_scope(scope["filters"])
        if _session_view(_owned(doc.name), physical) and all(semantic.readable(source, physical) for source in sources):
            _finish(message, "Completed", {"text": answer, "sources": sources, "references": citations})
        else:
            _finish(message, "Cancelled")
    except frappe.PermissionError:
        frappe.db.rollback()
        frappe.clear_last_message()
        _finish(message, "Cancelled")
    except Exception as exc:
        frappe.db.rollback()
        # Provider exceptions may contain prompt text. Keep the public error content-free.
        frappe.log_error(title="Dinext Document Chat", message=type(exc).__name__)
        _finish(message, "Failed")


def _finish(message, status, body=None):
    row = frappe.db.get_value(MESSAGE, message, ["session", "status"], as_dict=True, for_update=True)
    if row and row.status in ACTIVE and session_provider(row.session) == c.PROVIDER:
        frappe.db.set_value(MESSAGE, message, {
            "status": status, "content": _private(body) if body else None, "completed_at": now_datetime(),
        })


@frappe.whitelist(methods=["POST"])
def cancel_message(message: str) -> ChatMessageResponse:
    """Cancel an active answer in the user's conversation."""
    form_input: ChatMessageFormInput = {"message": message}
    message = form_input["message"]
    session = frappe.db.get_value(MESSAGE, message, "session")
    _visible_session(_owned(session, lock=True))
    _finish(message, "Cancelled")
    return get_message(message)


@frappe.whitelist(methods=["POST"])
def rename_session(session: str, title: str) -> RenameChatResponse:
    """Rename the user's conversation."""
    form_input: RenameChatFormInput = {"session": session, "title": title}
    session = form_input["session"]
    doc = _owned(session, lock=True)
    _visible_session(doc)
    if _active(session):
        frappe.throw(_("Wait for the response before renaming the conversation."))
    title = form_input["title"].strip()
    if not title or len(title) > 140:
        frappe.throw(_("Enter a valid conversation title."))
    scope = _read(doc.filters_json)
    physical = semantic.folder_scope(scope["filters"])
    pinned = _live_pin(scope["pinned"], physical) if scope["pinned"] else None
    sources = [pinned] if pinned else []
    for row in _rows(session, limit=500, descending=True):
        if row.status == "Completed" and row.content:
            body = _read(row.content)
            if all(semantic.readable(src, physical) for src in body["sources"]):
                sources.extend(body["sources"])
    scope.update(title=title, title_sources=_sources(sources))
    frappe.db.set_value(SESSION, session, "filters_json", _private(scope))
    return {"title": title}


@frappe.whitelist(methods=["POST"])
def delete_session(session: str) -> DeleteChatResponse:
    """Delete the user's conversation and its messages."""
    form_input: ChatSessionFormInput = {"session": session}
    session = form_input["session"]
    _owned(session, lock=True)
    if _active(session):
        frappe.throw(_("Cancel the active response before deleting the conversation."))
    frappe.db.delete(MESSAGE, {"session": session})
    frappe.db.delete(SESSION, {"name": session})
    return {"deleted": session}
