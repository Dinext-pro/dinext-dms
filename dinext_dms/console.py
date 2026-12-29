"""Personal views and permission-filtered Dinext data for the native console."""

import json
from pathlib import PurePath
from urllib.parse import urlencode

import frappe
from document_management.frappe_document_management.page.document_management_console.document_management_console import (
    SUPPORTED_EXTENSIONS as NATIVE_FILE_EXTENSIONS,
)
from frappe import _
from frappe.core.api.file import get_max_file_size
from frappe.utils import cint
from frappe.utils.password import decrypt, encrypt

from dinext_dms import catalog
from dinext_dms import constants as c
from dinext_dms import rag_config, revision_tags
from dinext_dms.access import (
    can_use_documents,
    catalog_target_reads,
    category_allowed,
    document_allowed,
    read_catalog_record,
    require_document,
    require_revision,
    revision_allowed,
    roles,
)
from dinext_dms.console_models import (
    ConsoleCatalogFormInput,
    ConsoleDocumentResponse,
    ConsoleFilters,
    ConsoleOptionsResponse,
    ConsolePageResponse,
    OpenDocumentFormInput,
    SavedViewResponse,
    SaveViewFormInput,
    StandaloneDocumentResponse,
)
from dinext_dms.console_settings import page_size as console_page_size
from dinext_dms.revision_tags import tag_options as _tag_options
from dinext_dms.identity import fingerprint
from dinext_dms.models import (
    CreationFieldsFormInput,
    CreationFieldsResponse,
    DeskAttachmentPreview,
    DocumentFormInput,
    DocumentRevisionFormInput,
    DocumentRevisionTargetFormInput,
    EditDocumentFormInput,
    EditDocumentResponse,
    RelatedDocumentsFormInput,
    RevisionActionResponse,
    RevisionFieldsResponse,
)
from dinext_dms.preview_handlers import allowed_upload_extensions, handler_for
from dinext_dms.versions import version_fields, version_filters

TAG = "Document Tag"
VIEW = "Document Saved View"
VIEW_PREFIX = "dinext-"
VIEW_SCHEMA = {"dinext_console": 1}
VIEW_MODES = {"grid", "large", "list"}


def _can_use_console():
    return can_use_documents(frappe.session.user)


def _json(value, default, expected_type):
    if value is None:
        return default
    try:
        parsed = frappe.parse_json(value)
    except (TypeError, ValueError):
        parsed = None
    if not isinstance(parsed, expected_type):
        frappe.throw(_("Invalid document filters."))
    return parsed


def _names(value):
    names = _json(value, [], list)
    if any(not isinstance(name, str) or not name or len(name) > 140 for name in names):
        frappe.throw(_("Invalid document filters."))
    return list(dict.fromkeys(names))


def _filters(value) -> ConsoleFilters:
    filters = _json(value, {}, dict)
    query = filters.get("query", "")
    scope = filters.get("scope") or "effective"
    processing_errors = filters.get("processing_errors", scope == "processing_errors")
    if scope in ("archive", "processing_errors"):
        scope = "effective"
    related_records = catalog.parse_related_records(filters)
    my_approvals = filters.get("my_approvals", False)
    view_mode = filters.get("view_mode") or "grid"
    sort_by = filters.get("sort_by") or "modified_desc"
    if (
        not isinstance(sort_by, str)
        or sort_by not in catalog.SORT_OPTIONS
        or not isinstance(query, str)
        or not isinstance(scope, str)
        or scope not in catalog.SCOPES
        or not isinstance(my_approvals, bool)
        or not isinstance(processing_errors, bool)
        or not isinstance(view_mode, str)
        or view_mode not in VIEW_MODES
        or (scope == "related" and not related_records)
    ):
        frappe.throw(_("Invalid document filters."))
    selected: ConsoleFilters = {
        "query": query.strip()[:180],
        "scope": scope,
        "processing_errors": processing_errors,
        "my_approvals": my_approvals,
        "related_records": related_records,
        "view_mode": view_mode,
        "sort_by": sort_by,
        "categories": _names(filters.get("categories")),
        "tags": _names(filters.get("tags")),
    }
    folder_mode = filters.get("folder_mode", False)
    folder = filters.get("folder", "")
    if not isinstance(folder_mode, bool) or not isinstance(folder, str) or len(folder) > 140:
        frappe.throw(_("Invalid document filters."))
    if folder_mode:
        selected.update(folder_mode=True, folder=folder)
    sidebar_width = filters.get("sidebar_width")
    if type(sidebar_width) in (int, float) and 0.3 <= sidebar_width <= 0.7:
        selected["sidebar_width"] = sidebar_width
    return selected


def _available(filters, tag_options, *, can_use=True, tree=None):
    if filters.get("folder_mode"):
        if not can_use:
            return False
        if filters["folder"]:
            from dinext_dms.folders import FolderTree

            tree = tree or FolderTree()
            if tree.policy.resolve(filters["folder"]) not in tree.visible:
                return False
    user = frappe.session.user
    user_roles = roles(user)
    return (
        (not filters["categories"] or can_use and all(
            category_allowed(category, user, user_roles) for category in filters["categories"]
        ))
        and set(filters["tags"]).issubset(row["name"] for row in tag_options)
        and catalog.related_records_allowed(filters["related_records"], user)
    )


def _with_tags(revisions, options):
    visible_tags = {tag.name: tag for tag in options}
    return {revision: [visible_tags[tag] for tag in tags if tag in visible_tags]
            for revision, tags in revision_tags.assignments(revisions).items()}


def _add_file_metadata(rows):
    visible = {row["name"]: row for row in rows}
    if not visible:
        return
    revisions = frappe.get_all(
        c.REVISION,
        filters={"name": ("in", list(visible))},
        fields=["name", "document", "source_version_id", "original_file", "original_sha256", "creation"],
    )
    sources = [row.source_version_id for row in revisions if row.source_version_id]
    versions = {
        row.name: row
        for row in frappe.get_all(
            c.VERSION,
            filters=version_filters(name=("in", sources)),
            fields=version_fields("name", "document", "file_name", "original_id", "file_checksum",
                                  "preview_checksum", "preview_status", "ocr_status"),
        )
    } if sources else {}
    for revision in revisions:
        version = versions.get(revision.source_version_id)
        if version and (
            version.document != revision.document or version.original_id != revision.original_file
            or version.file_checksum != revision.original_sha256
        ):
            version = None
        filename = version.file_name if version else None
        preview_ready = bool(
            version and (version.preview_checksum or PurePath(filename or "").suffix.lower() == ".pdf")
        )
        preview_status = version.preview_status if version else None
        visible[revision.name].update(
            document_date=revision.creation,
            filename=filename,
            preview_ready=preview_ready,
            preview_status="Skipped" if preview_status == "Completed" and not preview_ready else preview_status,
            ocr_status=version.ocr_status if version else None,
        )


def revision_preview(revision, filename, preview_ready) -> DeskAttachmentPreview | None:
    extension = PurePath(filename or "").suffix.lstrip(".").lower()
    if preview_ready:
        extension, representation = "pdf", "preview"
    elif extension in c.INLINE_PREVIEW_TYPES:
        representation = "inline"
    else:
        return None
    params = urlencode({"revision": revision, "representation": representation})
    return {"url": "/api/method/dinext_dms.api.read_revision?" + params, "format": extension}


def _extend_revision_previews(item):
    revision, filename = item["name"], item.get("filename")
    if not filename or item.get("preview_ready"):
        return
    if preview := revision_preview(revision, filename, False):
        item["inline_preview"] = preview
        return
    extension = PurePath(filename).suffix.lower()
    if not (handler := handler_for(extension)):
        return
    if handler.mode == "inline":
        params = urlencode({"revision": revision, "representation": "inline"})
        item["inline_preview"] = {
            "url": "/api/method/dinext_dms.api.read_revision?" + params,
            "format": extension[1:],
            "viewer": handler.viewer,
            "bundle": handler.bundle,
        }
    else:
        item["prepares_preview"] = True


def _filter_options():
    can_use = _can_use_console()
    return {
        **catalog.options(),
        "tags": _tag_options() if can_use else [],
        "can_save_view": can_use,
    }


def _add_filter_actions(settings, doctype, key):
    settings[f"can_create_{key}"] = frappe.has_permission(doctype, "create")
    if not frappe.has_permission(doctype, "write"):
        return
    for item in settings[key]:
        try:
            record = frappe.get_cached_doc(doctype, item["name"])
        except frappe.DoesNotExistError:
            frappe.clear_last_message()
            continue
        item["can_edit"] = record.has_permission("write") and record.has_permission("read")


@frappe.whitelist(methods=["GET"])
def options() -> ConsoleOptionsResponse:
    """Return filters and permitted console and upload actions."""
    settings = _filter_options()
    from dinext_dms.portability import max_import_size

    settings["chat_available"] = settings["can_save_view"] and rag_config.chat_configured()
    settings["semantic_available"] = settings["can_save_view"] and rag_config.configured()
    upload_limit = get_max_file_size()
    settings["upload_limits"] = {
        "managed": {"allowed_file_types": sorted(allowed_upload_extensions()), "max_file_size": upload_limit},
        "native": {"allowed_file_types": sorted(NATIVE_FILE_EXTENSIONS), "max_file_size": upload_limit},
        "zip": {"allowed_file_types": [".zip"], "max_file_size": max_import_size()},
    }
    if settings["can_save_view"]:
        _add_filter_actions(settings, c.CATEGORY, "categories")
        _add_filter_actions(settings, TAG, "tags")
    return settings


@frappe.whitelist(methods=["GET"])
def list_documents(filters=None, start=0, cursor: str | None = None) -> ConsolePageResponse:
    """List visible folders and documents in the console."""
    form_input: ConsoleCatalogFormInput = {"filters": filters, "start": start, "cursor": cursor}
    return _search_page(**form_input)


@frappe.whitelist(methods=["GET"])
def has_related_documents(target_doctype: str, target_name: str) -> bool:
    """Check whether a record has readable related documents."""
    form_input: RelatedDocumentsFormInput = {"target_doctype": target_doctype, "target_name": target_name}
    if not _can_use_console():
        return False
    try:
        result = catalog.list_documents(scope="related", page_size=1, **form_input)
    except frappe.PermissionError:
        frappe.clear_last_message()
        return False
    return bool(result["items"])


@frappe.whitelist(methods=["GET"])
def semantic_documents(filters=None, start=0, cursor: str | None = None) -> ConsolePageResponse:
    """Find readable effective revisions within the selected console filters."""
    form_input: ConsoleCatalogFormInput = {"filters": filters, "start": start, "cursor": cursor}
    return _search_page(semantic=True, **form_input)


@catalog_target_reads()
def _search_page(filters=None, *, start=0, semantic=False, cursor=None) -> ConsolePageResponse:
    from dinext_dms.search import is_number_query

    selected = _filters(filters)
    size = console_page_size()
    can_use = _can_use_console()
    tag_options = _tag_options() if can_use else []
    browser = None
    if can_use and selected.get("folder_mode"):
        from dinext_dms.folder_catalog import FolderBrowser

        browser = FolderBrowser(selected)
    if not _available(selected, tag_options, can_use=can_use, tree=browser.tree if browser else None):
        response: ConsolePageResponse = {"items": [], "next": None, "page_size": size, "unavailable": True}
        if browser and browser.folder and browser.folder not in browser.tree.visible:
            response["folder_unavailable"] = True
        return response
    explicit, query = catalog.split_identifier_query(selected["query"])
    user = frappe.session.user
    if name := catalog.readable_document_identifier(query, user):
        return _catalog_page(
            selected, tag_options, start, None, size, cursor=cursor, browser=browser, exact_document=name,
        )
    if (revision := catalog.identifier_record(c.REVISION, query)) and revision_allowed(revision, user):
        return _catalog_page(selected, tag_options, start, revision, size, cursor=cursor, browser=browser)
    if explicit:
        return {"items": [], "next": None, "page_size": size, "exact_match": True}

    # Unqualified numbers and codes can still match a registration number locally.
    if semantic and not is_number_query(query):
        if selected["scope"] == "working" or selected["processing_errors"] or selected["my_approvals"]:
            frappe.throw(_("Semantic search is available for effective documents."))
        return _semantic_page(selected, tag_options, size, start=start, cursor=cursor, browser=browser)
    return _catalog_page(selected, tag_options, start, None, size, cursor=cursor, browser=browser, exact_document="")


def _page_key(filters, start, size):
    return fingerprint(["dinext-dms-catalog", frappe.session.user, filters, start, size])


def _scan_position(token, filters, start, size):
    if not token or len(token) > 512:
        return 0
    try:
        position, _, signature = decrypt(token).partition(":")
    except frappe.ValidationError:
        frappe.clear_last_message()
        return 0
    if signature == _page_key(filters, start, size) and position.isascii() and position.isdecimal():
        return int(position)
    return 0


def _catalog_parameters(selected, revision=None, exact_document=None):
    return {
        key: selected[key] for key in (
            "scope", "processing_errors", "my_approvals", "sort_by", "query", "categories", "tags", "related_records",
        )
    } | {"include_action_revision": True, "exact_revision": revision, "exact_document": exact_document}


def _catalog_page(selected, tag_options, start, revision, size, *, cursor=None, browser=None,
                  exact_document=None) -> ConsolePageResponse:
    start = max(0, min(cint(start), 100000))
    if selected["scope"] == "effective":
        selected = {**selected, "scope": "catalog"}
    # The opaque continuation contains an internal row offset, which may include
    # records outside the user's access. Older callers can still use visible offsets.
    scan_start = (
        _scan_position(cursor, selected, start, size) if cursor is not None and frappe.conf.encryption_key else None
    )
    exact = bool(exact_document or revision)
    params = _catalog_parameters(selected, revision, exact_document)
    folders = browser.folder_rows() if browser and not exact else []
    stop = start + size
    prefix = browser.display_folders(folders[start:stop], params) if browser else []
    remaining = size - len(prefix)
    result = {"items": [], "next": None}
    if stop >= len(folders):
        result = catalog.list_documents(
            **params, start=max(0, start - len(folders)), scan_start=scan_start, page_size=max(1, remaining),
            physical_folders=browser.physical_scope() if browser else None, with_folder=bool(browser),
        )
    more = stop < len(folders) or result["next"] is not None or (not remaining and bool(result["items"]))
    rows = result["items"] if remaining else []
    if exact and not rows:
        return {"items": [], "next": None, "page_size": size, "exact_match": True}
    if browser:
        browser.decorate_documents(rows)
    tags = _with_tags((item["name"] for item in rows), tag_options)
    for item in rows:
        item["tags"] = tags[item["name"]]
    _add_file_metadata(rows)
    items = prefix + rows
    next_start = start + len(items) if more else None
    response: ConsolePageResponse = {"items": items, "next": next_start, "page_size": size}
    if exact:
        response["exact_match"] = True
    if remaining and next_start is not None and result.get("next_scan") is not None:
        response["next_cursor"] = encrypt(f"{result['next_scan']}:{_page_key(selected, next_start, size)}")
    if browser:
        response.update(browser.metadata())
    return response


def _workflow_actions(transitions, user_roles) -> list[RevisionActionResponse]:
    return [
        {
            "action": transition["action"],
            "next_state": transition["next_state"],
            "label": {
                c.APPROVE_ACTION: _("Approve"),
                c.REJECT_ACTION: _("Reject", context="DMS revision"),
            }.get(transition["action"]) or _(transition["action"]),
            "decision": {
                c.APPROVED: "approve",
                c.REJECTED: "reject",
            }.get(transition["next_state"]),
            "task_name": transition["targets"][0]["task_name"],
            "transition_uuid": transition["transition_uuid"],
            "comment_is_required": transition["comment_is_required"],
        }
        for transition in transitions
        if catalog.can_take_sidebar_action(transition, user_roles, include_editor_actions=True)
    ]


def _semantic_page(selected, tag_options, size, *, start, cursor, browser) -> ConsolePageResponse:
    from dinext_dms import semantic, semantic_catalog
    from dinext_dms.folder_catalog import FolderBrowser

    if not selected["query"]:
        frappe.throw(_("Enter a search query of up to 4000 characters."))
    config = semantic.get_config() if semantic.configured() else None
    folder = browser.tree.visible.get(browser.folder) if browser and browser.folder else None
    folder_creation = str(folder.creation) if folder else None
    scope = semantic_catalog.signature(selected, size, config, folder_creation)
    start = max(0, cint(start))
    saved = semantic_catalog.restore(cursor, start, scope) if cursor else None
    reset_paging = bool(cursor and not saved)
    if reset_paging:
        start = 0

    if saved:
        snapshot, entries, position = saved
        skip = 0
    else:
        snapshot, position, skip = None, 0, start
        matches = []
        if config:
            filters = semantic.parse_filters(selected)
            if semantic.folder_scope(filters, remember=True) != set():
                matches = semantic.ranked_documents(selected["query"], filters, config)
                semantic._refresh_reads()
                tag_options = _tag_options()
                if browser:
                    browser = FolderBrowser(selected)
        entries = matches

    if browser and browser.folder:
        folder = browser.tree.visible.get(browser.folder)
        if not folder or str(folder.creation) != folder_creation:
            return {"items": [], "next": None, "page_size": size, "unavailable": True, "folder_unavailable": True}
    if not _available(selected, tag_options, can_use=_can_use_console(), tree=browser.tree if browser else None):
        return {"items": [], "next": None, "page_size": size, "unavailable": True}

    folders = {row.name: row for row in browser.folder_rows()} if browser else {}
    if browser and not saved:
        browser.sort_semantic_matches(entries)
        entries = [{"folder": row.name, "creation": str(row.creation)} for row in folders.values()] + entries

    folder_rows, records, next_position = semantic_catalog.visible_page(
        entries, selected, folders, browser.physical_scope() if browser else None,
        position=position, skip=skip, size=size,
    )
    parents = {parent.name: parent for parent, _ in records}
    tags = _with_tags((record.name for _, record in records), tag_options)
    documents = [
        {
            **catalog.revision_view(record),
            **({"physical_folder": record.folder} if browser else {}),
            "company": parent.get(c.COMPANY),
            "category": parent.category,
            "tags": tags[record.name],
        }
        for parent, record in records
    ]
    catalog.add_page_actions(documents, parents)
    _add_file_metadata(documents)

    result: ConsolePageResponse = {"items": documents, "next": None, "page_size": size}
    if browser:
        browser.decorate_documents(documents)
        result.update(browser.metadata())
        result["items"] = browser.display_folders(folder_rows, _catalog_parameters(selected)) + documents
    if next_position is not None:
        next_start = start + len(result["items"])
        result["next"] = next_start
        result["next_cursor"] = semantic_catalog.continuation(snapshot, entries, scope, next_position, next_start)
    if reset_paging:
        result["reset_paging"] = True
    if not config:
        result["notice"] = _("Configure the Dinext embedding connection in Document Management Settings.")
    return result


@frappe.whitelist(methods=["GET"])
@catalog_target_reads()
def get_document(document: str) -> ConsoleDocumentResponse:
    """Return the managed document card with its readable revision history."""
    form_input: DocumentFormInput = {"document": document}
    return _document_details(**form_input)


def _selected_revision(card, revision=None, preferred_revision=None):
    requested = revision or preferred_revision
    selected = next((item for item in card["history"] if item["name"] == requested), None)
    if not selected and not revision:
        selected = card["effective"] or card["working"] or next(iter(card["history"]), None)
    if not selected:
        frappe.throw(_("Document is unavailable."), frappe.DoesNotExistError)
    return selected["name"]


def _document_details(document, *, include_workflow=True, revision=None, preferred_revision=None) -> ConsoleDocumentResponse:
    try:
        result = catalog.detail(document)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        frappe.clear_last_message()
        frappe.throw(_("Document is unavailable."), frappe.DoesNotExistError)
    parent = read_catalog_record(c.DOCUMENT, result["name"])
    if include_workflow:
        transitions = catalog.personal_revision_transitions(row["name"] for row in result["history"])
        user_roles = roles(frappe.session.user)
        for item in result["history"]:
            actions = _workflow_actions(transitions.get(item["name"], []), user_roles)
            if actions or item is result["working"]:
                item["approval_actions"] = actions
    from dinext_dms.sharing import can_share
    from dinext_dms.trash import can_manage_lifecycle

    selected = _selected_revision(result, revision, preferred_revision)
    selected_record = frappe.get_doc(c.REVISION, selected)
    card: ConsoleDocumentResponse = {
        **result,
        "can_share": bool(result["effective"] and can_share(parent, result["effective"]["name"])),
        "expiry_date": parent.get("expiry_date"),
        "review_date": parent.get("review_date"),
        "can_edit_tags": document_allowed(parent, frappe.session.user, "edit", revision=selected_record),
        "can_trash": can_manage_lifecycle(parent, frappe.session.user),
        "tags": _with_tags((selected,), _tag_options())[selected],
    }
    _add_file_metadata(card["history"])
    for item in card["history"]:
        _extend_revision_previews(item)
    return card


@frappe.whitelist(methods=["GET"])
@catalog_target_reads()
def open_document(
    document: str, revision: str | None = None, sidebar: int = 0, preferred_revision: str | None = None,
) -> ConsoleDocumentResponse | StandaloneDocumentResponse:
    """Open a managed or standalone document and include fields for the sidebar."""
    from dinext_dms.access import is_managed_name
    from dinext_dms.standalone_card import detail

    form_input: OpenDocumentFormInput = {
        "document": document, "revision": revision, "sidebar": sidebar, "preferred_revision": preferred_revision,
    }
    document, revision = form_input["document"], form_input.get("revision")
    sidebar = bool(cint(form_input.get("sidebar")))
    try:
        if is_managed_name(document):
            preferred = form_input.get("preferred_revision")
            result = _document_details(document, include_workflow=not sidebar, revision=revision, preferred_revision=preferred)
            if sidebar:
                selected = _selected_revision(result, revision, preferred)
                result["selected_revision"] = selected
                result["card_fields"] = get_revision_fields(document, selected)
            return result

        standalone = detail(document, revision)
        if sidebar:
            standalone["card_fields"] = get_revision_fields(document, standalone["standalone"].get("revision"))
        return standalone
    except (frappe.PermissionError, frappe.DoesNotExistError):
        frappe.clear_last_message()
        frappe.throw(_("Document is unavailable."), frappe.DoesNotExistError)


def _workflow_diagram_available(source):
    try:
        from dinext_common.workflow_approval.diagram import aggregate_available
    except ModuleNotFoundError as error:
        if error.name != "dinext_common.workflow_approval.diagram":
            raise
        return False
    return aggregate_available(source)


@frappe.whitelist(methods=["GET"])
@catalog_target_reads()
def get_revision_fields(document: str, revision: str | None = None) -> RevisionFieldsResponse:
    """Return readable fields and edit rules for the selected revision."""
    from dinext_dms.access import is_managed_name
    from dinext_dms.document_fields import managed_payload, standalone_payload
    from document_management.frappe_document_management.utils.document_provider import get_standalone_document

    form_input: DocumentRevisionFormInput = {"document": document, "revision": revision}
    revision = form_input.get("revision")
    if is_managed_name(form_input["document"]):
        if not revision:
            frappe.throw(_("Select a revision."))
        source = read_catalog_record(c.REVISION, revision)
        parent = read_catalog_record(c.DOCUMENT, form_input["document"])
        fields = managed_payload(parent, source)
        fields["can_edit_tags"] = document_allowed(parent, frappe.session.user, "edit", revision=source)
        from dinext_dms.checklists import projection

        if checklists := projection(source):
            fields["checklists"] = checklists
    else:
        source = get_standalone_document(form_input["document"])
        fields = standalone_payload(source, revision)
    return {**fields, "workflow_diagram_available": _workflow_diagram_available(source)}


@frappe.whitelist(methods=["GET"])
def get_revision_actions(document: str, revision: str) -> list[RevisionActionResponse]:
    """Return the current user's Workflow transitions for a visible revision."""
    form_input: DocumentRevisionTargetFormInput = {"document": document, "revision": revision}
    parent = frappe.get_doc(c.DOCUMENT, form_input["document"])
    record = frappe.get_doc(c.REVISION, form_input["revision"])
    require_revision(record, parent=parent)
    transitions = catalog.personal_revision_transitions([record.name])
    return _workflow_actions(transitions.get(record.name, []), roles(frappe.session.user))


@frappe.whitelist(methods=["GET"])
def get_creation_fields(category=None, company=None, document=None, reuse_original=0, reuse_revision=None) -> CreationFieldsResponse:
    """Return editable and required fields for a new document or revision."""
    from dinext_dms.document_fields import creation_payload

    form_input: CreationFieldsFormInput = {
        "category": category, "company": company, "document": document,
        "reuse_original": reuse_original, "reuse_revision": reuse_revision,
    }
    return creation_payload(**form_input)


@frappe.whitelist(methods=["POST"])
def edit_document(document: str, revision=None, changes=None, expected=None, operation_id=None) -> EditDocumentResponse:
    """Save permitted changes to the selected revision or standalone document."""
    from dinext_dms.access import is_managed_name
    from dinext_dms.document_fields import edit_managed, edit_standalone
    from document_management.frappe_document_management.utils.document_provider import require_standalone

    form_input: EditDocumentFormInput = {
        "document": document, "revision": revision, "changes": changes, "expected": expected,
        "operation_id": operation_id,
    }
    document = form_input["document"]
    if is_managed_name(document):
        return edit_managed(
            document, form_input.get("revision"), form_input.get("changes"), form_input.get("expected"),
            operation_id=form_input.get("operation_id") or frappe.generate_hash(length=24),
        )
    parent = require_standalone(frappe.get_doc(c.DOCUMENT, document, for_update=True))
    return edit_standalone(parent, form_input.get("changes"), form_input.get("expected"))


@frappe.whitelist(methods=["POST"])
def quick_edit(document: str, revision: str, title=None, document_number=None,
               expiry_date=None, review_date=None, operation_id=None) -> EditDocumentResponse:
    from dinext_dms.document_fields import edit_managed, stamp

    parent = frappe.get_doc(c.DOCUMENT, document)
    source = frappe.get_doc(c.REVISION, revision)
    changes = {key: value for key, value in {
        "title": title, "document_code": document_number, "expiry_date": expiry_date, "review_date": review_date,
    }.items() if value is not None}
    return edit_managed(
        document, revision, changes, stamp(parent, source),
        operation_id=operation_id or frappe.generate_hash(length=24), legacy=True,
    )


@frappe.whitelist(methods=["POST"])
def update_tags(document: str, add=None, remove=None, revision: str | None = None):
    from dinext_dms.access import require_revision_edit

    parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
    selected = revision or _selected_revision(catalog.detail(document))
    record = frappe.get_doc(c.REVISION, selected, for_update=True)
    require_revision_edit(record, parent=parent)
    allowed = {tag.name: tag for tag in _tag_options()}
    additions, removals = set(_names(add)), set(_names(remove))
    if (
        additions.intersection(removals)
        or not removals.issubset(allowed)
        or any(not allowed.get(name) or not allowed[name].is_active for name in additions)
    ):
        frappe.throw(_("One or more tags are unavailable."))
    revision_tags.edit(selected, additions, removals)
    return _with_tags((selected,), list(allowed.values()))[selected]


def _require_view_access():
    if not _can_use_console():
        frappe.throw(_("You do not have access to document views."), frappe.PermissionError)
    return frappe.session.user


def _stored_filters(value):
    try:
        stored = json.loads(value or "{}")
    except (TypeError, ValueError):
        return None
    if isinstance(stored, dict) and stored.get("dinext_console") == VIEW_SCHEMA["dinext_console"]:
        return stored
    return None


def rename_saved_folder(old, new, creation):
    """Keep the native File identity in Dinext views when File Manager renames or moves a folder."""
    views = frappe.get_all(
        VIEW, filters={"name": ("like", VIEW_PREFIX + "%"), "filters_json": ("like", "%folder_creation%")},
        fields=["name", "filters_json"], order_by="name",
    )
    def matches(value):
        stored = _stored_filters(value)
        return stored if (stored and stored.get("folder") == old and stored.get("folder_creation") == str(creation)) else None

    for view in views:
        if matches(view.filters_json):
            # A concurrent save may have selected another folder while this rename was waiting.
            value = frappe.db.get_value(VIEW, view.name, "filters_json", for_update=True)
            if stored := matches(value):
                stored["folder"] = new
                frappe.db.set_value(VIEW, view.name, "filters_json", json.dumps(stored, ensure_ascii=False),
                                    update_modified=False)


@frappe.whitelist(methods=["GET"])
def list_saved_views() -> list[SavedViewResponse]:
    """List the user's saved views with currently accessible filters."""
    if not _can_use_console():
        return []
    tag_options = _tag_options()
    saved: list[SavedViewResponse] = []
    tree = None
    for row in frappe.get_all(
        VIEW,
        filters={"user": frappe.session.user, "name": ("like", VIEW_PREFIX + "%")},
        fields=["name", "view_name", "filters_json"],
        order_by="view_name, name",
    ):
        if stored := _stored_filters(row.filters_json):
            filters = _filters(stored)
            folder = filters.get("folder")
            if folder and tree is None:
                from dinext_dms.folders import FolderTree

                tree = FolderTree()
            row_folder = tree.visible.get(tree.policy.resolve(folder)) if folder else None
            if row_folder:
                filters["folder"] = tree.safe_reference(row_folder.name)
            folder_unavailable = bool(folder and (not row_folder or (
                stored.get("folder_creation") and stored["folder_creation"] != str(row_folder.creation)
            )))
            saved.append(
                {
                    "name": row.name,
                    "view_name": row.view_name,
                    "filters": filters if not folder_unavailable and _available(filters, tag_options, tree=tree) else None,
                    **({"folder_unavailable": True} if folder_unavailable else {}),
                }
            )
    return saved


@frappe.whitelist(methods=["POST"])
def save_saved_view(view_name: str, filters) -> SavedViewResponse:
    """Save a named console view for the current user."""
    form_input: SaveViewFormInput = {"view_name": view_name, "filters": filters}
    user = _require_view_access()
    title = (form_input["view_name"] or "").strip()
    if not title or len(title) > 140:
        frappe.throw(_("Enter a valid view name."))
    values = _filters(form_input["filters"])
    tree = None
    if values.get("folder"):
        from dinext_dms.folders import FolderTree

        tree = FolderTree()
    if not _available(values, _tag_options(), tree=tree):
        frappe.throw(_("One or more saved filters are unavailable."))

    name = VIEW_PREFIX + fingerprint([user, title.casefold()])
    # Serialize saves of the same user's views, including the first save of a name.
    frappe.db.get_value("User", user, "name", for_update=True)
    previous = frappe.db.get_value(
        VIEW, name, ["name", "user", "filters_json"], as_dict=True, for_update=True
    )
    if previous and (previous.user != user or not _stored_filters(previous.filters_json)):
        frappe.throw(_("Saved view is unavailable."), frappe.DoesNotExistError)
    doc = frappe.get_doc(VIEW, name, for_update=True) if previous else frappe.new_doc(VIEW)
    doc.user = user
    doc.view_name = title
    stored = {**VIEW_SCHEMA, **values}
    if tree:
        folder = tree.policy.resolve(values["folder"])
        stored["folder_creation"] = str(tree.visible[folder].creation)
        stored["folder"] = tree.policy.reference(folder) or folder
        values["folder"] = tree.safe_reference(folder)
    doc.filters_json = json.dumps(stored, ensure_ascii=False)
    if previous:
        doc.save(ignore_permissions=True)
    else:
        doc.insert(ignore_permissions=True, set_name=name)
    return {"name": doc.name, "view_name": title, "filters": values}


@frappe.whitelist(methods=["POST"])
def delete_saved_view(view: str) -> None:
    user = _require_view_access()
    row = frappe.db.get_value(
        VIEW, {"name": view, "user": user}, ["name", "filters_json"], as_dict=True, for_update=True
    )
    if not row or not row.name.startswith(VIEW_PREFIX) or not _stored_filters(row.filters_json):
        frappe.throw(_("Saved view is unavailable."), frappe.DoesNotExistError)
    frappe.db.delete(VIEW, {"name": row.name, "user": user})
