"""Frappe Link queries for selecting records from DMS dialogs."""

from itertools import chain

import frappe
from frappe import share
from frappe.desk import search
from frappe.utils import cint

from dinext_dms import constants as c
from dinext_dms.access import check_target, company_allowed, roles
from dinext_dms.link_rules import check_link_target
from dinext_dms.target_records import target_meta


def _can_choose():
    user = frappe.session.user
    return user == "Administrator" or bool(roles(user).intersection(c.ROLES))


def _page_length(page_len):
    return min(max(1, cint(page_len)), 50)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def search_types(doctype, txt, searchfield, start, page_len, filters=None):
    if doctype != "DocType" or not _can_choose():
        return []
    start = max(0, cint(start))
    needle = txt[:140].casefold()
    names = frappe.get_all("DocType", filters={"istable": 0}, pluck="name", order_by="name asc")
    matches = [(name,) for name in names if needle in name.casefold() or needle in frappe._(name).casefold()]
    return matches[start:start + _page_length(page_len)]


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
def search_records(doctype, txt, searchfield, start, page_len, filters=None):
    if not _can_choose() or not (meta := target_meta(doctype)):
        return []
    filters = frappe.parse_json(filters) if filters else {}
    purpose = filters.get("purpose") if isinstance(filters, dict) else None
    user = frappe.session.user
    if purpose == "filter":
        if doctype == "Company":
            needle = txt[:140].strip().casefold()
            companies = [
                (name,) for name in frappe.get_all("Company", pluck="name", order_by="name")
                if needle in name.casefold() and company_allowed(name, user)
            ]
            offset = max(0, cint(start))
            return companies[offset:offset + _page_length(page_len)]
        purpose = "read"

    def can_choose(name):
        if purpose in {"read", "write"}:
            return check_target(doctype, name, user=user, permission=purpose)
        return check_link_target(doctype, name, user=user)
    remaining = _page_length(page_len)
    skip = max(0, cint(start))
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
