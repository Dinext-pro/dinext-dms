app_name = "dinext_dms"
app_title = "Dinext DMS"
app_publisher = "Dinext"
app_description = "Document control and archive integration for Dinext"
app_email = "ikhmel@dinext.ru"
required_apps = ["erpnext", "document_management", "dinext_common"]

after_install = "dinext_dms.setup.configure"
after_migrate = "dinext_dms.setup.configure"

has_permission = {
    "Dinext Document Revision": "dinext_dms.access.revision_permission",
}
permission_query_conditions = {
    "Dinext Document Revision": "dinext_dms.access.revision_query",
}
for _internal in ("Dinext Document", "Dinext Document Reference", "Dinext Document Version", "Dinext Document Tag"):
    has_permission[_internal] = "dinext_dms.access.deny_internal"
    permission_query_conditions[_internal] = "dinext_dms.access.hide_internal"

workflow_approval_lock_dependencies = ["dinext_dms.approvals.lock_dependencies"]
workflow_approval_domain_handlers = {
    "Dinext Document Revision": {"validate_vote": "dinext_dms.approvals.validate_vote"},
}
workflow_approval_fingerprint_excluded_fields = [
    {
        "Dinext Document Revision": ["review_requested", "sealed_at", "review_key", "register_key"],
    }
]
workflow_approval_email_context = ["dinext_dms.approvals.email_context"]
doc_events = {
    doctype: {"on_trash": "dinext_dms.approvals.retain_history"}
    for doctype in ("Workflow Task", "Workflow Process", "Workflow Document Context")
}
doc_events["DocShare"] = {
    "before_insert": "dinext_dms.access.validate_native_share",
    "validate": "dinext_dms.access.validate_native_share",
}
doc_events["Purchase Invoice"] = {"before_validate": "dinext_dms.evidence.set_invoice_evidence"}
doc_events["File"] = {"validate": "dinext_dms.access.validate_document_attachment"}
doctype_js = {
    doctype: "public/js/business_documents.js" for doctype in ["Project", "Task", "Contract", "CRM Deal"]
}


page_js = {"document-management-console": "public/js/document_console.js"}

dinext_settings_workspace_children = ["Document Management"]
app_include_js = ["/assets/dinext_dms/js/document_navigation.js"]
override_whitelisted_methods = {
    "frappe.client.validate_link": "dinext_dms.link_permissions.validate_link",
    "frappe.desk.search.get_link_title": "dinext_dms.link_permissions.get_link_title",
    "frappe.desk.search.search_link": "dinext_dms.link_permissions.search_link",
    "frappe.desk.search.search_widget": "dinext_dms.link_permissions.search_widget",
    "frappe.utils.global_search.search": "dinext_dms.link_permissions.search_global",
    "frappe.desk.desktop.get_desktop_page": "dinext_dms.navigation.get_desktop_page",
    "dinext_common.workspace_hub.get_workspace_hub": "dinext_dms.navigation.get_workspace_hub",
    "dinext_common.workspace_hub.get_dinext_hub": "dinext_dms.navigation.get_dinext_hub",
}
