"""Tag assignments are a mutable projection of a single managed revision."""

import frappe

from dinext_dms import constants as c


def _visible(link):
    return (link.manual_tag == 1) | (link.automatic_tag == 1)


def tag_options(names=None):
    if names == [] or not frappe.has_permission("Document Tag", "read"):
        return []
    filters = {"name": ("in", names)} if names is not None else {}
    return frappe.get_list("Document Tag", filters=filters, fields=["name", "color", "is_active"],
                           order_by="name", limit_page_length=0)


def tagged_revisions(tags):
    link = frappe.qb.DocType(c.REVISION_TAG)
    return frappe.qb.from_(link).select(link.revision).where(_visible(link) & link.tag.isin(sorted(tags)))


def assignments(revisions):
    result = {revision: [] for revision in revisions}
    if result:
        link = frappe.qb.DocType(c.REVISION_TAG)
        rows = (
            frappe.qb.from_(link).select(link.revision, link.tag)
            .where(link.revision.isin(list(result)) & _visible(link)).orderby(link.tag).run(as_dict=True)
        )
        for row in rows:
            result[row.revision].append(row.tag)
    return result


def matches(revision, tags):
    if not tags:
        return True
    link = frappe.qb.DocType(c.REVISION_TAG)
    return bool(revision and tagged_revisions(tags).where(link.revision == revision).limit(1).run())


def _rows(revision):
    return {row.tag: row for row in frappe.get_all(
        c.REVISION_TAG, filters={"revision": revision},
        fields=["name", "tag", "manual_tag", "automatic_tag", "matched_signature", "suppressed_signature"],
    )}


def _write(revision, tag, row, **changes):
    fields = {
        "manual_tag": 0, "automatic_tag": 0, "matched_signature": None, "suppressed_signature": None,
    }
    if row:
        fields.update({key: row.get(key) for key in fields})
    fields.update(changes)
    if not any(fields[key] for key in ("manual_tag", "automatic_tag", "suppressed_signature")):
        if row:
            frappe.db.delete(c.REVISION_TAG, {"name": row.name})
    elif not row:
        frappe.get_doc(doctype=c.REVISION_TAG, revision=revision, tag=tag, **fields).insert(ignore_permissions=True)
    elif any(row.get(key) != value for key, value in fields.items()):
        frappe.db.set_value(c.REVISION_TAG, row.name, fields)


def edit(revision, additions, removals):
    """The caller has checked access and holds the revision lock."""
    rows = _rows(revision)
    for tag in sorted(additions):
        _write(revision, tag, rows.get(tag), manual_tag=1, suppressed_signature=None)
    for tag in sorted(removals):
        if row := rows.get(tag):
            suppressed = row.matched_signature if row.automatic_tag else row.suppressed_signature
            _write(revision, tag, row, manual_tag=0, automatic_tag=0, suppressed_signature=suppressed)


def apply_automatic(revision, evaluations, active_rules):
    """Apply confirmed evaluations under the revision lock. Missing responses are inconclusive."""
    rows = _rows(revision)
    for tag in rows.keys() - active_rules:
        _write(revision, tag, rows[tag], automatic_tag=0, matched_signature=None, suppressed_signature=None)
    for tag, (signature, matched) in evaluations.items():
        row = rows.get(tag)
        suppressed = row.suppressed_signature if row and row.suppressed_signature == signature else None
        _write(revision, tag, row, automatic_tag=int(matched and not suppressed),
               matched_signature=signature if matched else None, suppressed_signature=suppressed)


def carry_manual(revision, source):
    tags = frappe.get_all(c.REVISION_TAG, filters={"revision": source, "manual_tag": 1}, pluck="tag")
    edit(revision, tags, ())


def migrate_document_tags(document):
    filters = {"parent": document, "parenttype": c.DOCUMENT, "parentfield": c.TAGS_FIELD}
    tags = set(frappe.get_all(c.TAG_LINK, filters=filters, pluck="tag")) - {None, ""}
    if not tags:
        return
    revisions = frappe.get_all(c.REVISION, filters={"document": document}, pluck="name", order_by="name")
    for revision in revisions:
        frappe.db.get_value(c.REVISION, revision, "name", for_update=True)
        edit(revision, tags, ())
    if revisions:
        frappe.db.delete(c.TAG_LINK, filters)
