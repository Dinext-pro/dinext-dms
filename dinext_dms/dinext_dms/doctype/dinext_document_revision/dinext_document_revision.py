import frappe
from frappe import _
from frappe.model.document import Document

from dinext_dms import constants as c
from dinext_dms.access import permission_user
from dinext_dms.revisions import guard_current_fields, publish_revision, standard_submit, validate_revision


class DinextDocumentRevision(Document):
    def has_permission(self, permtype="read", *, debug=False, user=None):
        user = user or frappe.session.user
        if user == "Administrator" or self.flags.ignore_permissions:
            return super().has_permission(permtype, debug=debug, user=user)
        with permission_user(user):
            return frappe.has_permission(
                self.doctype, permtype, self, debug=debug, user=user, ignore_share_permissions=True
            )

    def save(self, *args, **kwargs):
        with standard_submit(self):
            return super().save(*args, **kwargs)

    def validate(self):
        validate_revision(self)

    def on_update(self):
        publish_revision(self)

    def before_update_after_submit(self):
        guard_current_fields(self)
        if self.has_value_changed(c.ACK_STATE) and not frappe.flags.in_dinext_workflow_finalization:
            frappe.throw(_("Use a Workflow action to change acknowledgment state."), frappe.PermissionError)

    def before_change(self):
        frappe.throw(_("Save revision changes through the Documents page."), frappe.PermissionError)

    def on_trash(self):
        frappe.throw(_("Document revisions are kept with their approval history."), frappe.PermissionError)

    def before_rename(self, *args, **kwargs):
        frappe.throw(_("A revision identifier cannot be changed."), frappe.PermissionError)
