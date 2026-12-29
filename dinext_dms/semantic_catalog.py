"""Short-lived continuations for the ranked Desk results."""

from uuid import uuid4

import frappe
from frappe.utils.password import decrypt, encrypt

from dinext_dms import catalog, revision_tags, semantic
from dinext_dms import constants as c
from dinext_dms.identity import fingerprint

SNAPSHOT_TTL = 600


def signature(filters, size, config, folder_creation):
    criteria = {key: value for key, value in filters.items() if key not in {"view_mode", "sidebar_width"}}
    embedding = (semantic._signature(config), config.min_semantic_score) if config else None
    return fingerprint([frappe.local.site, frappe.session.user, criteria, size, embedding, folder_creation])


def _cache_key(snapshot):
    return f"dinext-dms:semantic-console:v1:{snapshot}"


def restore(cursor, start, scope):
    if len(cursor) > 512:
        return None
    try:
        snapshot, position, expected_start = decrypt(cursor).split(":")
        position = int(position)
        expected_start = int(expected_start)
    except frappe.ValidationError:
        frappe.clear_last_message()
        return None
    except ValueError:
        return None
    if start != expected_start:
        return None
    saved = frappe.cache.get_value(_cache_key(snapshot), expires=True)
    if saved and saved[0] == scope and 0 <= position < len(saved[1]):
        return snapshot, saved[1], position
    return None


def continuation(snapshot, entries, scope, position, next_start):
    if snapshot is None:
        snapshot = uuid4().hex
        frappe.cache.set_value(_cache_key(snapshot), (scope, entries), expires_in_sec=SNAPSHOT_TTL)
    return encrypt(f"{snapshot}:{position}:{next_start}")


def visible_page(entries, selected, folders, physical, *, position, skip, size):
    """Collect a page and locate the next currently visible hit in the saved order."""
    companies, references = catalog.related_constraints(selected["related_records"])
    categories, tags = set(selected["categories"]), set(selected["tags"])
    folder_rows, records = [], []
    for index in range(position, len(entries)):
        entry = entries[index]
        folder = None
        if "folder" in entry:
            folder = folders.get(entry["folder"])
            if not folder or str(folder.creation) != entry["creation"]:
                continue
        else:
            pair = semantic.current_match(entry, physical)
            if not pair:
                continue
            parent, record = pair
            if (companies and parent.get(c.COMPANY) not in companies) or (categories and parent.category not in categories):
                continue
            if references is not None:
                linked = references.get(parent.name, ())
                if None not in linked and record.name not in linked:
                    continue
            if not revision_tags.matches(record.name, tags):
                continue
        if skip:
            skip -= 1
            continue
        if len(folder_rows) + len(records) == size:
            return folder_rows, records, index
        if folder:
            folder_rows.append(folder)
        else:
            records.append((parent, record))
    return folder_rows, records, None
