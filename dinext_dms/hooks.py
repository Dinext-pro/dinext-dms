app_name = "dinext_dms"
app_title = "Dinext DMS"
app_publisher = "Dinext"
app_description = "Document control and archive integration for Dinext"
app_email = "ikhmel@dinext.ru"
required_apps = ["erpnext", "document_management", "dinext_common"]

after_install = [
    "dinext_dms.setup.configure",
    "dinext_dms.setup.install_default_categories",
    "dinext_dms.navigation.configure_navigation",
]
after_migrate = "dinext_dms.setup.configure"

has_permission = {
    "Dinext Document Revision": "dinext_dms.access.revision_permission",
    "Dinext Document Acknowledgment": "dinext_dms.acknowledgment.has_permission",
    "Document Share Link": "dinext_dms.sharing.share_link_permission",
}
permission_query_conditions = {
    "Dinext Document Revision": "dinext_dms.access.revision_query",
    "Dinext Document Acknowledgment": "dinext_dms.acknowledgment.permission_query",
    "Document Share Link": "dinext_dms.sharing.share_link_query",
    "User Group Member": "dinext_dms.approver_selection.member_query",
}
for _internal in ("Dinext Document", "Dinext Document Reference", "Dinext Document Version", "Dinext Document Tag"):
    has_permission[_internal] = "dinext_dms.access.deny_internal"
    permission_query_conditions[_internal] = "dinext_dms.access.hide_internal"

for _chat_type in ("Dinext Chat Session", "Dinext Chat Message"):
    has_permission[_chat_type] = "dinext_dms.access.deny_internal"
    permission_query_conditions[_chat_type] = "dinext_dms.access.hide_internal"

document_management_disable_standalone_ai = True
document_management_excluded_index_doctypes = [
    "Dinext Document", "Dinext Document Revision", "Dinext Document Version", "Dinext Document Tag",
    "Dinext Document Reference", "Dinext Chat Session", "Dinext Chat Message", "Dinext DMS Link Rule",
    "Dinext Document Acknowledgment",
]
document_management_archive_checks = ["dinext_dms.integrity.check_managed_archive"]
document_management_folder_ingestion = "dinext_dms.lifecycle.ingest_folder_file"
document_management_reminder_permission = {"dinext_dms": "dinext_dms.lifecycle.can_receive_reminder"}

workflow_approval_lock_dependencies = ["dinext_dms.approvals.lock_dependencies"]
workflow_approval_domain_handlers = {
    "Dinext Document Revision": {
        "validate_vote": "dinext_dms.approvals.validate_vote",
        "vote_context": "dinext_dms.approvals.vote_context",
    },
    "Dinext Document Acknowledgment": {"validate_vote": "dinext_dms.acknowledgment.validate_vote"},
}
workflow_approval_fingerprint_excluded_fields = [
    {
        "Dinext Document Revision": [
            "review_requested", "sealed_at", "review_key", "register_key", "acknowledgment_state",
            "current_field_values", "approval_outcome", "publication_status", "superseded_by", "effective_date",
            # The roster is set before review and protected by the revision controller.
            "assigned_approvers",
            # Native folder renames update the live Link while the sealed snapshot retains the original path.
            "folder",
        ],
    }
]
workflow_approval_vote_completed = ["dinext_dms.approvals.validate_acknowledgment_choice"]
workflow_approval_email_context = ["dinext_dms.approvals.email_context"]
workflow_approval_email_dependencies = ["dinext_dms.acknowledgment.email_dependencies"]
workflow_approval_email_permission = ["dinext_dms.approvals.workflow_email_permission"]
workflow_approval_scoped_digest_item = ["dinext_dms.approvals.acknowledgment_digest_item"]
doc_events = {
    doctype: {"on_trash": "dinext_dms.approvals.retain_history"}
    for doctype in ("Workflow Task", "Workflow Process", "Workflow Document Context")
}
doc_events["DocShare"] = {
    "before_insert": ["dinext_dms.access.validate_native_share", "dinext_dms.sharing.guard_native_share"],
    "validate": ["dinext_dms.access.validate_native_share", "dinext_dms.sharing.guard_native_share"],
}
doc_events["Document Management Settings"] = {
    "on_update": ["dinext_dms.rag_config.rebuild_after_settings_change"],
    "validate": [
        "dinext_dms.link_rules.validate_settings",
        "dinext_dms.rag_config.validate_settings",
        "dinext_dms.document_fields.validate_version_settings",
    ],
}
for _metadata_doctype in ("Custom Field", "Property Setter", "DocType"):
    doc_events[_metadata_doctype] = {"validate": "dinext_dms.document_fields.validate_field_metadata"}
doc_events["Document"] = {
    "validate": ["dinext_dms.link_rules.validate_native_context", "dinext_dms.folders.guard_document_folder"],
    "before_change": "dinext_dms.folders.guard_document_folder",
    "on_change": "dinext_dms.file_markers.document_changed",
    "after_delete": "dinext_dms.file_markers.document_changed",
}
doc_events["File"] = {
    "validate": [
        "dinext_dms.access.validate_document_attachment",
        "dinext_dms.desk_attachments.validate_file_context",
        "dinext_dms.folders.guard_file_folder",
        "dinext_dms.file_markers.validate_file",
    ],
    "before_change": ["dinext_dms.folders.guard_file_folder", "dinext_dms.file_markers.file_db_change"],
    "on_change": "dinext_dms.file_markers.file_db_change",
    "on_trash": "dinext_dms.folders.guard_folder_delete",
    "before_rename": "dinext_dms.folders.guard_folder_rename",
    "after_rename": "dinext_dms.folders.after_folder_rename",
}

doc_events["Dinext Document Revision"] = {
    event: "dinext_dms.file_markers.revision_changed" for event in ("on_change", "after_delete")
}
for _version_type in ("Document Version", "Dinext Document Version"):
    doc_events[_version_type] = {
        event: "dinext_dms.file_markers.version_changed" for event in ("on_change", "after_delete")
    }


doctype_js = {
    "Document Category": "public/js/document_category.js",
    "Document Management Settings": "public/js/document_management_settings.js",
}
doctype_list_js = {"Document": "public/js/document_list.js"}
override_doctype_class = {"Customize Form": "dinext_dms.document_fields.DinextCustomizeForm"}

page_js = {
    "document-management-console": "public/js/document_console.js",
    "document-chat": "public/js/document_chat.js",
}

dinext_settings_workspace_children = ["Document Management"]
app_include_js = [
    "/assets/dinext_dms/js/document_navigation.js",
    "/assets/dinext_dms/js/desk_attachments.js",
]
app_include_css = ["/assets/dinext_dms/css/desk_attachments.css"]
update_website_context = ["dinext_dms.navigation.update_apps_page_context"]
override_whitelisted_methods = {
    "frappe.desk.form.load.getdoctype": "dinext_dms.document_desk.getdoctype",
    "document_management.frappe_document_management.doctype.document_management_settings.document_management_settings.check_system_health":
        "dinext_dms.rag_config.check_system_health",
    "frappe.desk.form.load.getdoc": "dinext_dms.document_desk.getdoc",
    "frappe.desk.form.load.get_docinfo": "dinext_dms.document_desk.get_docinfo",
    "document_management.frappe_document_management.utils.file_crypto.enqueue_encrypt_existing_documents":
        "dinext_dms.integrity.enqueue_encrypt_existing_documents",
    "frappe.client.get": "dinext_dms.document_desk.client_get",
    "frappe.client.validate_link": "dinext_dms.link_permissions.validate_link",
    "frappe.desk.search.get_link_title": "dinext_dms.link_permissions.get_link_title",
    "frappe.desk.search.search_link": "dinext_dms.link_permissions.search_link",
    "frappe.desk.search.search_widget": "dinext_dms.link_permissions.search_widget",
    "frappe.utils.global_search.search": "dinext_dms.link_permissions.search_global",
    "frappe.desk.desktop.get_desktop_page": "dinext_dms.navigation.get_desktop_page",
    "dinext_common.workspace_hub.get_workspace_hub": "dinext_dms.navigation.get_workspace_hub",
    "dinext_common.workspace_hub.get_dinext_hub": "dinext_dms.navigation.get_dinext_hub",
}


doc_events["Document Share Link"] = {
    event: "dinext_dms.sharing.guard_share_link" for event in ("validate", "on_trash", "before_rename")
}
doc_events["Document Category"] = {"validate": [
    "dinext_dms.sharing.guard_category_policy", "dinext_dms.document_fields.validate_category",
]}

document_management_guest_share_resolver = {"dinext_dms": "dinext_dms.sharing.resolve_guest_share"}
after_request = [
    "dinext_dms.document_desk.redact_native_revision_response",
    "document_management.frappe_document_management.utils.document_sharing.set_guest_share_page_headers",
]
after_job = ["dinext_dms.tagging.after_ocr_job"]
scheduler_events = {
    "cron": {"*/5 * * * *": ["dinext_dms.release.activate_due_revisions"]},
    "hourly": ["dinext_dms.portability.cleanup_expired_packages", "dinext_dms.processing.recover_stale_versions"],
}
