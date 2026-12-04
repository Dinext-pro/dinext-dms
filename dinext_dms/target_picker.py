"""Frappe Link queries for selecting records from DMS dialogs."""

from collections import defaultdict
from itertools import chain, islice

import frappe
from frappe import share
from frappe.desk import search
from frappe.utils import cint

from dinext_dms import catalog
from dinext_dms import constants as c
from dinext_dms.access import can_use_documents, check_target, company_allowed, roles
from dinext_dms.link_rules import allowed_link_doctypes, check_link_target, link_doctypes_allowed
from dinext_dms.models import TargetPickerFormInput
from dinext_dms.target_records import target_meta

_RELATED_FILTERS = {"filter", "trash_filter"}


def _purpose(filters):
    filters = frappe.parse_json(filters) if filters else {}
    purpose = filters.get("purpose") if isinstance(filters, dict) else None
    return purpose if isinstance(purpose, str) else None


def _related_targets(trashed):
    targets = defaultdict(set)
    for company, doctype, name in frappe.get_all(
        c.DOCUMENT, filters={c.OWNER_FIELD: c.PROVIDER, "is_deleted": int(trashed)},
        fields=[c.COMPANY, c.TARGET_DOCTYPE, c.TARGET_NAME], distinct=True, as_list=True,
    ):
        if company:
            targets["Company"].add(company)
        if doctype and name:
            targets[doctype].add(name)

    document = frappe.qb.DocType(c.DOCUMENT)
    reference = frappe.qb.DocType(c.REFERENCE)
    for doctype, name in (
        frappe.qb.from_(reference)
        .join(document).on(reference.document == document.name)
        .select(reference.target_doctype, reference.target_name)
        .distinct()
        .where(
            (document[c.OWNER_FIELD] == c.PROVIDER) & (document.is_deleted == int(trashed))
            & (reference.relation != c.DETACHED_ATTACHMENT)
        )
        .run()
    ):
        if doctype and name:
            targets[doctype].add(name)

    # A link to a File also makes the record that holds the attachment searchable.
    file_contexts = [["attached_to_doctype", "in", [c.DOCUMENT, c.REVISION, c.VERSION, "Document Version"]]]
    if files := targets.get("File"):
        file_contexts.append(["name", "in", sorted(files)])
    for doctype, name in frappe.get_all(
        "File", filters={"is_folder": 0, "attached_to_name": ("is", "set")},
        or_filters=file_contexts, fields=["attached_to_doctype", "attached_to_name"], distinct=True, as_list=True,
    ):
        if doctype and name:
            targets[doctype].add(name)
    return targets


def _has_related_match(doctype, name, *, trashed):
    criteria = {"scope": "related", "related_records": [{"doctype": doctype, "name": name}]}
    # Permission diagnostics from speculative catalog reads are not picker messages.
    messages = frappe.local.message_log
    frappe.clear_messages()
    try:
        if trashed:
            from dinext_dms.trash import list_trashed

            return bool(list_trashed(filters=criteria)["items"])
        return bool(catalog.list_documents(**criteria, page_size=1)["items"])
    except (frappe.DoesNotExistError, frappe.PermissionError):
        return False
    finally:
        frappe.local.message_log = messages


def _can_choose():
    user = frappe.session.user
    return user == "Administrator" or bool(roles(user).intersection(c.ROLES))


def _page_length(page_len):
    return min(max(1, cint(page_len)), 50)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def search_types(doctype, txt, searchfield, start, page_len, filters=None) -> list[tuple[str]]:
    """List DocTypes available for the requested DMS operation."""
    form_input: TargetPickerFormInput = {
        "doctype": doctype, "txt": txt, "searchfield": searchfield,
        "start": start, "page_len": page_len, "filters": filters,
    }
    if form_input["doctype"] != "DocType":
        return []
    purpose = _purpose(form_input.get("filters"))
    if purpose == "settings":
        if not frappe.has_permission(c.SETTINGS, "write"):
            return []
    elif not _can_choose():
        return []
    start = max(0, cint(form_input["start"]))
    needle = form_input["txt"][:140].casefold()
    related = None
    trashed = purpose == "trash_filter"
    if purpose in _RELATED_FILTERS:
        if not can_use_documents(frappe.session.user):
            return []
        related = _related_targets(trashed)
    if related is not None:
        names = sorted(related)
    else:
        criteria = {"istable": 0}
        if purpose in {None, "link"} and (allowed := allowed_link_doctypes()):
            criteria["name"] = ("in", sorted(allowed))
        names = frappe.get_all("DocType", filters=criteria, pluck="name", order_by="name asc")
    matching = (name for name in names if needle in name.casefold() or needle in frappe._(name).casefold())
    if related is not None:
        matching = (
            doctype for doctype in matching
            if any(_has_related_match(doctype, name, trashed=trashed) for name in sorted(related[doctype]))
        )
    return [(name,) for name in islice(matching, start, start + _page_length(form_input["page_len"]))]


def _candidates(meta, txt, start, limit):
    if meta.issingle:
        if not start and txt.casefold() in meta.name.casefold():
            return [(meta.name,)]
        return []
    if meta.name == c.DOCUMENT:
        return frappe.get_all(
            c.DOCUMENT, fields=["name", "title"], as_list=True,
            or_filters={"name": ("like", f"%{txt}%"), "title": ("like", f"%{txt}%")},
            order_by="name asc", start=start, limit=limit,
        )
    try:
        if meta.is_virtual:
            records = frappe.get_list(
                meta.name, fields=["name"], filters={"name": ("like", f"%{txt}%")},
                start=start, page_length=limit,
            )
            return [(row["name"],) for row in records if isinstance(row, dict) and row.get("name")]
        return search.search_widget(meta.name, txt, start=start, page_length=limit)
    except (frappe.PermissionError, NotImplementedError):
        frappe.clear_last_message()
        return []


def _listed_matches(meta, txt):
    seen = set()
    for offset in range(0, 5_000, 50):
        candidates = _candidates(meta, txt, offset, 50)
        new = [row for row in candidates if row and row[0] not in seen]
        if not new:
            break
        seen.update(row[0] for row in new)
        yield from new
        if len(candidates) < 50:
            break


def _shared_matches(meta, txt, user):
    if meta.issingle:
        return
    needle = txt.casefold()
    for name in share.get_shared(meta.name, user=user):
        if needle in name.casefold():
            yield (name,)
            continue
        title_field = meta.get_field(meta.title_field) if meta.title_field else None
        if not title_field or title_field.permlevel:
            continue
        if target := check_target(meta.name, name, user=user):
            if needle in str(target.get(meta.title_field) or "").casefold():
                yield (name,)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def search_records(doctype, txt, searchfield, start, page_len, filters=None) -> list[tuple[object, ...] | list[object]]:
    """Find readable or linkable records using the native Link query format."""
    form_input: TargetPickerFormInput = {
        "doctype": doctype, "txt": txt, "searchfield": searchfield,
        "start": start, "page_len": page_len, "filters": filters,
    }
    doctype, txt = form_input["doctype"], form_input["txt"]
    if not _can_choose() or not (meta := target_meta(doctype)):
        return []
    purpose = _purpose(form_input.get("filters"))
    user = frappe.session.user
    if purpose in _RELATED_FILTERS:
        if doctype == "Company":
            needle = txt[:140].strip().casefold()
            companies = [
                (name,) for name in frappe.get_all("Company", pluck="name", order_by="name")
                if needle in name.casefold() and company_allowed(name, user)
            ]
            offset = max(0, cint(form_input["start"]))
            return companies[offset:offset + _page_length(form_input["page_len"])]
        purpose = "read"
    if purpose not in {"read", "write"} and not link_doctypes_allowed(doctype):
        return []

    def can_choose(name):
        if purpose in {"read", "write"}:
            return check_target(doctype, name, user=user, permission=purpose)
        return check_link_target(doctype, name, user=user)
    remaining = _page_length(form_input["page_len"])
    skip = max(0, cint(form_input["start"]))
    txt = txt[:140].strip()
    known_name = ((txt,),) if txt else ()
    candidates = chain(known_name, _listed_matches(meta, txt), _shared_matches(meta, txt, user))
    seen = set()
    result = []
    for row in candidates:
        name = row[0]
        if name in seen:
            continue
        seen.add(name)
        if not can_choose(name):
            continue
        if skip:
            skip -= 1
            continue
        result.append(row)
        if len(result) == remaining:
            break
    return result
