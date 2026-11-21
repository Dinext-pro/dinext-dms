import frappe
from frappe import _
from frappe.model.document import Document

from dinext_dms.access import permission_user
from dinext_dms.revisions import publish_revision, validate_revision


class DinextDocumentRevision(Document):
    def has_permission(self, permtype="read", *, debug=False, user=None):
        user = user or frappe.session.user
        if user == "Administrator" or self.flags.ignore_permissions:
            return super().has_permission(permtype, debug=debug, user=user)
        with permission_user(user):
            return frappe.has_permission(
                self.doctype, permtype, self, debug=debug, user=user, ignore_share_permissions=True
            )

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
