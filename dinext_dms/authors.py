"""Resolve the profile recorded as the owner of a document revision."""

import frappe

PROFILE_FIELDS = ["name", "full_name", "email"]


def profile(owner):
    if owner:
        return frappe.db.get_value("User", owner, PROFILE_FIELDS, as_dict=True)


def profiles(owners):
    names = sorted({owner for owner in owners if owner})
    if not names:
        return {}
    rows = frappe.get_all("User", filters={"name": ("in", names)}, fields=PROFILE_FIELDS)
    return {row.name: row for row in rows}


def label(author):
    if not author:
        return ""
    return (author.full_name or "").strip() or (author.email or "").strip()
