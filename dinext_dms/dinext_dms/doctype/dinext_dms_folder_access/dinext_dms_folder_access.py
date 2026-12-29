from frappe.model.document import Document

from dinext_dms import scope_access


class DinextDMSFolderAccess(Document):
    def has_permission(self, permtype="read", *, debug=False, user=None):
        return self.flags.ignore_permissions and scope_access.internal_write_allowed(self.folder)

    def before_insert(self):
        scope_access.require_internal_write(self.folder)

    def validate(self):
        scope_access.require_internal_write(self.folder)
        if self.has_value_changed("folder") and not self.is_new():
            scope_access.unavailable()

    def before_change(self):
        scope_access.require_internal_write(self.folder)

    def on_trash(self):
        scope_access.require_internal_write(self.folder)

    def before_rename(self, *args, **kwargs):
        scope_access.unavailable()
