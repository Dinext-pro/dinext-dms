import frappe
from dinext_common.workflow_approval.scenarios.compat import is_authorized_finalization
from frappe import _
from frappe.model.document import Document

from dinext_dms.acknowledgment import starting_revision


class DinextDocumentAcknowledgment(Document):
    def has_permission(self, permtype="read", *, debug=False, user=None):
        if permtype == "write" and is_authorized_finalization(self, user=user):
            return True
        return super().has_permission(permtype, debug=debug, user=user)

    def before_insert(self):
        if not self.revision or starting_revision.get() != self.revision:
            frappe.throw(_("Start acknowledgment from the Documents page."), frappe.PermissionError)

    def validate(self):
        if self.is_new():
            return
        if not is_authorized_finalization(self) or any(
            self.has_value_changed(field)
            for field in ("document", "revision", "title", "document_number", "revision_number", "category", "operation_key")
        ):
            frappe.throw(_("Use a Workflow action to change acknowledgment state."), frappe.PermissionError)

    def before_change(self):
        frappe.throw(_("Use a Workflow action to change acknowledgment state."), frappe.PermissionError)

    def on_trash(self):
        frappe.throw(_("Document acknowledgments are kept with their history."), frappe.PermissionError)

    def before_rename(self, *args, **kwargs):
        frappe.throw(_("An acknowledgment identifier cannot be changed."), frappe.PermissionError)
