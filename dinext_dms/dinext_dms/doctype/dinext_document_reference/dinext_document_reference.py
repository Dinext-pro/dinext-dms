import frappe
from frappe.model.document import Document


class DinextDocumentReference(Document):
    def has_permission(self, permtype="read", *, debug=False, user=None):
        if (user or frappe.session.user) == "Administrator" or self.flags.ignore_permissions:
            return super().has_permission(permtype, debug=debug, user=user)
        return False
