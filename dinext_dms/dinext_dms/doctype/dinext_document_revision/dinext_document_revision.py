import frappe
from frappe import _
from frappe.model.document import Document

from dinext_dms import constants as c
from dinext_dms import release, revisions
from dinext_dms.access import (
    REVISION_PRIMARY_FIELDS, permission_user, require_primary_record_read, require_revision, revision_primary_is_visible,
)
from dinext_dms.revisions import guard_current_fields, publish_revision, standard_submit, validate_revision


class DinextDocumentRevision(Document):
    def has_permission(self, permtype="read", *, debug=False, user=None):
        user = user or frappe.session.user
        from dinext_common.workflow_approval.scenarios.compat import is_authorized_finalization

        if user == "Administrator" or self.flags.ignore_permissions or is_authorized_finalization(self, user=user):
            return super().has_permission(permtype, debug=debug, user=user)
        with permission_user(user):
            return frappe.has_permission(
                self.doctype, permtype, self, debug=debug, user=user, ignore_share_permissions=True
            )

    def apply_fieldlevel_read_permissions(self):
        super().apply_fieldlevel_read_permissions()
        user = frappe.session.user
        if user != "Administrator" and not revision_primary_is_visible(self.document, user):
            for key in REVISION_PRIMARY_FIELDS:
                self.set(key, None)

    def before_print(self, print_settings):
        if frappe.session.user != "Administrator":
            with require_primary_record_read():
                require_revision(self)

    def save(self, *args, **kwargs):
        with standard_submit(self):
            return super().save(*args, **kwargs)

    def validate(self):
        validate_revision(self)

    def before_submit(self):
        release.before_submit(self)

    def before_cancel(self):
        if revisions._WRITE.get() != "supersede":
            frappe.throw(_("Submit a successor to supersede this revision."), frappe.PermissionError)

    def get_invalid_links(self, is_submittable=False):
        invalid, cancelled = super().get_invalid_links(is_submittable)
        for field, name, message in cancelled.copy():
            if field != "predecessor":
                continue
            previous = frappe.db.get_value(
                c.REVISION, name, ["document", "revision_number", "publication_status", "superseded_by"],
                as_dict=True,
            )
            if (
                previous and previous.document == self.document and previous.revision_number < self.revision_number
                and previous.publication_status == c.SUPERSEDED and previous.superseded_by
                and frappe.db.get_value(c.REVISION, previous.superseded_by, "document") == self.document
            ):
                cancelled.remove((field, name, message))
        return invalid, cancelled

    def on_update(self):
        publish_revision(self)

    def before_update_after_submit(self):
        guard_current_fields(self)
        previous = self.get_doc_before_save()
        from dinext_dms.checklists import preserve_snapshot

        preserve_snapshot(self, previous)
        revisions.guard_assigned_approvers(self, previous)
        release.guard_release_fields(self, previous, False, None)
        if self.has_value_changed(c.ACK_STATE):
            from dinext_dms.approvals import guard_acknowledgment_update

            guard_acknowledgment_update(self, previous)

    def before_change(self):
        frappe.throw(_("Save revision changes through the Documents page."), frappe.PermissionError)

    def on_trash(self):
        frappe.throw(_("Document revisions are kept with their approval history."), frappe.PermissionError)

    def before_rename(self, *args, **kwargs):
        frappe.throw(_("A revision identifier cannot be changed."), frappe.PermissionError)
