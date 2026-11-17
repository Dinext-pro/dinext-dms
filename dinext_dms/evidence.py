"""Bind registered or approved DMS evidence to a purchase invoice's workflow fingerprint."""

import frappe
from frappe import _

from dinext_dms import constants as c
from dinext_dms.identity import canonical_json

EVIDENCE_FIELD = "custom_dinext_evidence_manifest"


def set_invoice_evidence(invoice, method=None):
    if invoice.meta.has_field(EVIDENCE_FIELD):
        invoice.set(EVIDENCE_FIELD, invoice_evidence(invoice))


def invoice_evidence(invoice):
    if invoice.is_new():
        return None
    rows = frappe.get_all(
        c.REFERENCE,
        filters={
            "target_doctype": "Purchase Invoice",
            "target_name": invoice.name,
            "target_creation": invoice.creation,
            "relation": "Evidence",
        },
        fields=["revision", "document"],
        order_by="revision asc",
    )
    manifest = []
    for row in rows:
        revision = frappe.db.get_value(
            c.REVISION,
            row.revision,
            [
                "document",
                "workflow_state",
                "sealed_at",
                "content_fingerprint",
                "original_sha256",
            ],
            as_dict=True,
        )
        if (
            not revision
            or revision.document != row.document
            or not revision.sealed_at
            or (revision.workflow_state not in {c.APPROVED, c.REGISTERED})
        ):
            frappe.throw(_("A document listed as evidence is unavailable."))
        manifest.append(
            {
                "revision": row.revision,
                "sha256": revision.original_sha256,
                "content_fingerprint": revision.content_fingerprint,
            }
        )
    return canonical_json(manifest) if manifest else None
