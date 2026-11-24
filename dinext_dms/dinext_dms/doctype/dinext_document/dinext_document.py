import frappe
from frappe import _
from frappe.model.document import Document


class DinextDocument(Document):
    def validate(self):
        frappe.throw(_("Document is unavailable."), frappe.PermissionError)

    def on_trash(self):
        frappe.throw(_("Document is unavailable."), frappe.PermissionError)
