app_name = "dinext_dms"
app_title = "Dinext DMS"
app_publisher = "Dinext"
app_description = "Document control and archive integration for Dinext"
app_email = "ikhmel@dinext.ru"
required_apps = ["erpnext", "document_management", "dinext_common"]

after_install = [
    "dinext_dms.setup.configure",
    "dinext_dms.patches.apply_scope_access.execute",
    "dinext_dms.setup.install_default_categories",
    "dinext_dms.navigation.configure_navigation",
]
after_migrate = "dinext_dms.setup.configure"

has_permission = {
    "Document": "dinext_dms.file_access.guard_standard_document",
    "File": "dinext_dms.file_access.permission",
    "Dinext DMS Folder Access": "dinext_dms.scope_access.deny_direct_access",
    "Dinext Document Reference": "dinext_dms.access.deny_internal",
    "Dinext Document Revision Tag": "dinext_dms.access.deny_internal",
    "Dinext Document Revision": "dinext_dms.access.revision_permission",
    "Document Share Link": "dinext_dms.sharing.share_link_permission",
    "Document Version": "dinext_dms.versions.version_permission",
}
permission_query_conditions = {
    "Document": "dinext_dms.file_access.document_query",
    "File": "dinext_dms.file_access.query",
    "Dinext DMS Folder Access": "dinext_dms.scope_access.hide_direct_access",
    "Dinext Document Reference": "dinext_dms.access.hide_internal",
    "Dinext Document Revision Tag": "dinext_dms.access.hide_internal",
    "Document Tag Link": "dinext_dms.tag_links.tag_link_query",
    "Dinext Document Revision": "dinext_dms.access.revision_query",
    "Document Share Link": "dinext_dms.sharing.share_link_query",
    "Document Version": "dinext_dms.versions.version_query",
    "User Group Member": "dinext_dms.approver_selection.member_query",
}
final_has_permission = {
    "Document": has_permission["Document"],
    "File": has_permission["File"],
    "Dinext DMS Folder Access": has_permission["Dinext DMS Folder Access"],
}
final_permission_query_conditions = {name: permission_query_conditions[name] for name in final_has_permission}

for _chat_type in ("Document Chat Session", "Document Chat Message"):
    has_permission[_chat_type] = "dinext_dms.chat_storage.standalone_permission"
    permission_query_conditions[_chat_type] = "dinext_dms.chat_storage.standalone_query"

document_management_excluded_index_doctypes = [
    "Dinext Document Revision",
    "Dinext Document Revision Tag",
    "Dinext DMS Folder Access",
    "Dinext Document Reference", "Document Chat Session", "Document Chat Message", "Dinext DMS Link Rule",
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
}
workflow_approval_fingerprint_excluded_fields = [
    {
        "Dinext Document Revision": [
            "review_requested", "ack_requested", "sealed_at", "review_key", "register_key", "acknowledgment_state",
            "current_field_values", "approval_outcome", "publication_status", "superseded_by", "effective_date",
            "dinext_checklist_snapshot",
            "tagging_checkpoint", "tagging_state",
            # The roster is set before review and protected by the revision controller.
            "assigned_approvers",
            # Native folder renames update the live Link while the sealed snapshot retains the original path.
            "folder",
        ],
    }
]
workflow_approval_vote_completed = ["dinext_dms.approvals.validate_acknowledgment_choice"]
workflow_approval_email_context = ["dinext_dms.approvals.email_context"]
workflow_approval_email_dependencies = ["dinext_dms.approvals.email_dependencies"]
workflow_approval_email_permission = ["dinext_dms.approvals.workflow_email_permission"]
workflow_approval_scoped_digest_item = ["dinext_dms.approvals.acknowledgment_digest_item"]
doc_events = {
    doctype: {"on_trash": "dinext_dms.approvals.retain_history"}
    for doctype in ("Workflow Task", "Workflow Process", "Workflow Document Context")
}
doc_events["DocShare"] = {
    event: [
        "dinext_dms.access.validate_native_share",
        "dinext_dms.file_access.guard_share",
        "dinext_dms.sharing.guard_native_share",
        "dinext_dms.chat_storage.guard_share",
    ]
    for event in ("before_insert", "validate")
}
doc_events["Document Management Settings"] = {
    "on_update": ["dinext_dms.rag_config.rebuild_after_settings_change"],
    "validate": [
        "dinext_dms.console_settings.validate_settings",
        "dinext_dms.link_rules.validate_settings",
        "dinext_dms.rag_config.validate_settings",
        "dinext_dms.document_fields.validate_version_settings",
    ],
}
for _metadata_doctype in ("Custom Field", "Property Setter", "DocType"):
    doc_events[_metadata_doctype] = {"validate": "dinext_dms.document_fields.validate_field_metadata"}
doc_events["Document"] = {
    "validate": [
        "dinext_dms.link_rules.validate_native_context",
        "dinext_dms.file_access.guard_document_write",
        "dinext_dms.folders.guard_document_folder",
        "dinext_dms.versions.guard_document_versions",
        "dinext_dms.tag_links.guard_document_tags",
    ],
    "before_change": ["dinext_dms.file_access.guard_document_write", "dinext_dms.folders.guard_document_folder"],
    "on_trash": "dinext_dms.file_access.guard_document_write",
    "on_change": "dinext_dms.file_markers.document_changed",
    "after_delete": "dinext_dms.file_markers.document_changed",
}
doc_events["File"] = {
    "validate": [
        "dinext_dms.access.validate_document_attachment",
        "dinext_dms.desk_attachments.validate_file_context",
        "dinext_dms.folders.guard_file_folder",
        "dinext_dms.file_access.guard_file_write",
        "dinext_dms.file_markers.validate_file",
    ],
    "before_change": ["dinext_dms.folders.guard_file_folder", "dinext_dms.file_access.guard_file_write",
                      "dinext_dms.file_markers.file_db_change"],
    "on_change": "dinext_dms.file_markers.file_db_change",
    "on_update": "dinext_dms.folders.ensure_folder_settings",
    "on_trash": ["dinext_dms.file_access.guard_delete", "dinext_dms.folders.guard_folder_delete"],
    "before_rename": ["dinext_dms.file_access.guard_rename", "dinext_dms.folders.guard_folder_rename"],
    "after_rename": "dinext_dms.folders.after_folder_rename",
}

doc_events["Dinext Document Revision"] = {
    event: "dinext_dms.file_markers.revision_changed" for event in ("on_change", "after_delete")
}
doc_events["Document Version"] = {
    **dict.fromkeys(("on_change", "after_delete"), "dinext_dms.file_markers.version_changed"),
    **dict.fromkeys(
        ("validate", "before_change", "on_trash", "before_rename", "before_cancel", "before_update_after_submit"),
        "dinext_dms.versions.guard_version_write",
    ),
}

doc_events["Document Tag Link"] = dict.fromkeys(
    ("validate", "before_change", "on_trash", "before_rename"), "dinext_dms.tag_links.guard_tag_link_write",
)
doc_events["Document Tag"] = dict.fromkeys(
    ("on_update", "on_trash", "after_rename"), "dinext_dms.tagging.on_tag_change",
)


doctype_js = {
    "Document Category": "public/js/document_category.js",
    "Document Management Settings": "public/js/document_management_settings.js",
}
doctype_list_js = {"Document": "public/js/document_list.js"}
override_doctype_class = {
    "File": "dinext_dms.file_access.ScopedFile",
    "Customize Form": "dinext_dms.document_fields.DinextCustomizeForm",
    "Scheduled Job Type": "dinext_dms.archive_audit.ArchiveAuditScheduledJobType",
    "Document Chat Session": "dinext_dms.chat_storage.DinextChatSession",
    "Document Chat Message": "dinext_dms.chat_storage.DinextChatMessage",
}

page_js = {
    "document-management-console": "public/js/document_console.js",
    "document-chat": "public/js/document_chat.js",
}

dinext_dms_preview_handlers = [
    "dinext_dms.preview_handlers.dxf_handler",
    "dinext_dms.preview_handlers.glb_handler",
]

dinext_settings_workspace_children = ["Document Management"]
app_include_js = [
    "/assets/dinext_dms/js/access_settings.js",
    "/assets/dinext_dms/js/document_navigation.js",
    "/assets/dinext_dms/js/desk_attachments.js",
]
app_include_css = [
    "/assets/dinext_dms/css/desk_attachments.css",
    "/assets/dinext_dms/css/access_settings.css",
]
update_website_context = ["dinext_dms.navigation.update_apps_page_context"]
dinext_dashboard_target_access = ["dinext_dms.navigation.target_access"]

override_whitelisted_methods = {
    "frappe.desk.form.load.getdoctype": "dinext_dms.document_desk.getdoctype",
    "document_management.frappe_document_management.doctype.document_management_settings.document_management_settings.check_system_health":
        "dinext_dms.rag_config.check_system_health",
    "frappe.desk.form.load.getdoc": "dinext_dms.document_desk.getdoc",
    "frappe.desk.form.load.get_docinfo": "dinext_dms.document_desk.get_docinfo",
    "frappe.desk.form.load.get_filtered_attachments": "dinext_dms.file_access.get_filtered_attachments",
    "document_management.frappe_document_management.utils.file_crypto.enqueue_encrypt_existing_documents":
        "dinext_dms.integrity.enqueue_encrypt_existing_documents",
    "document_management.frappe_document_management.utils.archive_sanity.run_document_archive_sanity_check":
        "dinext_dms.archive_audit.run_document_archive_sanity_check",
    "frappe.client.get": "dinext_dms.document_desk.client_get",
    "frappe.core.api.file.zip_files": "dinext_dms.file_access.zip_files",
    "frappe.client.validate_link": "dinext_dms.link_permissions.validate_link",
    "frappe.desk.search.get_link_title": "dinext_dms.link_permissions.get_link_title",
    "frappe.desk.search.search_link": "dinext_dms.link_permissions.search_link",
    "frappe.desk.search.search_widget": "dinext_dms.link_permissions.search_widget",
    "frappe.utils.global_search.search": "dinext_dms.link_permissions.search_global",
    "frappe.desk.desktop.get_desktop_page": "dinext_dms.navigation.get_desktop_page",
}


_native_chat_page = "document_management.frappe_document_management.page.document_chat.document_chat"
for _method in (
    "list_sessions", "get_session", "get_message", "ask_question", "cancel_message",
    "update_session_filters", "rename_session", "delete_session",
):
    override_whitelisted_methods[f"{_native_chat_page}.{_method}"] = f"dinext_dms.chat_storage.{_method}"


doc_events["Document Share Link"] = {
    event: "dinext_dms.sharing.guard_share_link" for event in ("validate", "on_trash", "before_rename")
}
doc_events["Document Category"] = {"validate": [
    "dinext_dms.sharing.guard_category_policy", "dinext_dms.document_fields.validate_category",
    "dinext_dms.scope_access.validate_category",
]}

document_management_guest_share_resolver = {"dinext_dms": "dinext_dms.sharing.resolve_guest_share"}
before_request = [
    "dinext_dms.scope_access.guard_internal_route",
    "dinext_dms.chat_storage.route_chat_upload_callback",
    "dinext_dms.versions.guard_native_version_request",
]
after_request = [
    "dinext_dms.file_access.filter_native_response",
    "dinext_dms.document_desk.redact_native_revision_response",
    "dinext_dms.versions.redact_version_response",
    "document_management.frappe_document_management.utils.document_sharing.set_guest_share_page_headers",
]
after_job = ["dinext_dms.tagging.after_ocr_job"]
scheduler_events = {
    "all": ["dinext_dms.tagging.scan_pending"],
    "cron": {"*/5 * * * *": ["dinext_dms.release.activate_due_revisions"]},
    "hourly": ["dinext_dms.portability.cleanup_expired_packages", "dinext_dms.processing.recover_stale_versions"],
}

# Permission-filtered search of effective managed revisions.
portal_search_providers = ["dinext_dms.portal_search.search", "dinext_dms.portal_search.semantic_search"]
portal_search_provider_info = [
    {
        "method": portal_search_providers[0], "application": "Dinext DMS",
        "label": "DMS Full-Text Search", "mode": "Full Text",
        "description": "Search titles, document numbers and readable file and scan text.",
        "health": "dinext_dms.portal_search.text_health",
    },
    {
        "method": portal_search_providers[1], "application": "Dinext DMS",
        "label": "DMS Semantic Search", "mode": "Semantic", "confirmed": True,
        "description": "Enter or Search sends the submitted query to the embedding service configured in DMS.",
        "health": "dinext_dms.portal_search.semantic_health",
    },
]
portal_search_rebuilders = ["dinext_dms.portal_search.queue_rebuild"]

dinext_dashboard_providers = ["dinext_dms.navigation.dashboard_sources"]


checklist_document_policy = {"Dinext Document Revision": "dinext_dms.checklists.permission"}
checklist_document_context = {"Dinext Document Revision": "dinext_dms.checklists.write_context"}
