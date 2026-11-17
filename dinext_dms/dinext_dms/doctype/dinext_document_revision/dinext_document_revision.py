import frappe
from frappe import _
from frappe.model.document import Document

from dinext_dms.revisions import publish_revision, validate_revision


class DinextDocumentRevision(Document):
    def validate(self):
        validate_revision(self)

    def on_update(self):
        publish_revision(self)

    def before_change(self):
        frappe.throw(_("Save revision changes through the Documents page."), frappe.PermissionError)

    def on_trash(self):
        frappe.throw(_("Document revisions are kept with their approval history."), frappe.PermissionError)

    def before_rename(self, *args, **kwargs):
        frappe.throw(_("A revision identifier cannot be changed."), frappe.PermissionError)
