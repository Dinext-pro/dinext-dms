function localizeSystemHealth() {
    const dialog = frappe.msg_dialog;
    if (!dialog || window.cur_dialog !== dialog
            || window.cur_frm?.doctype !== "Document Management Settings"
            || dialog.header.find(".modal-title").text() !== __("Document Management System Health")) return;

    const endpointLabels = new Map([
        ["chat", __("Chat", null, "DMS system health")],
        ["embedding", __("Embeddings", null, "DMS system health")],
        ["embeddings", __("Embeddings", null, "DMS system health")],
        ["ocr", __("OCR")],
    ]);
    const content = dialog.msg_area.get(0);
    for (const heading of content.querySelectorAll("h5")) {
        if (heading.textContent === __("AI Endpoints")) heading.textContent = __("Dinext AI Connections");
    }
    for (const cell of content.querySelectorAll("td:first-child")) {
        const match = cell.textContent.match(/^([a-z]+) \((.*)\)$/);
        if (!match || !endpointLabels.has(match[1])) continue;
        cell.textContent = endpointLabels.get(match[1]) + " (" + __(match[2]) + ")";
        const detail = cell.nextElementSibling?.lastChild;
        if (detail?.nodeType === Node.TEXT_NODE && detail.data.trim() === "Local") {
            detail.data = " " + __("Local", null, "DMS provider location");
        }
    }
    for (const paragraph of content.querySelectorAll("p")) {
        const label = paragraph.firstChild;
        const stockIndexLabel = __("RAG Index");
        if (label?.nodeType === Node.TEXT_NODE && label.data.startsWith(stockIndexLabel + ":")) {
            label.data = label.data.replace(stockIndexLabel, __("Dinext Semantic Index"));
        }
        const detail = paragraph.lastChild;
        const match = detail?.nodeType === Node.TEXT_NODE && detail.data.match(/^\s*(\d+) chunks\s*$/);
        if (match) detail.data = " " + __("{0} chunks", [match[1]]);
    }
}

frappe.ui.form.on("Document Management Settings", {
    setup(frm) {
        const dialogEvent = "frappe.ui.Dialog:shown.dinextDmsSystemHealth";
        $(document).off(dialogEvent, localizeSystemHealth).on(dialogEvent, localizeSystemHealth);
        frm.set_query("custom_dinext_link_doctypes", () => ({
            query: "dinext_dms.target_picker.search_types",
            filters: { purpose: "settings" },
        }));
    },
    async refresh(frm) {
        frm.set_df_property("provider_guide_section", "label", __("Document Management Provider Overview"));
        frm.set_df_property("chat_provider", "description", __(
            "Select OpenAI Compatible for Dinext document chat and automatic tag classification. The other options are standalone Document Management providers."
        ));
        frm.set_df_property("embedding_provider", "description", __(
            "Select OpenAI Compatible for Dinext semantic search. The other options are standalone Document Management providers."
        ));
        frm.set_df_property("chat_endpoint", "description", __("Base URL of the OpenAI-compatible Dinext chat service."));
        frm.set_df_property("embedding_endpoint", "description", __("Base URL of the OpenAI-compatible Dinext embedding service."));
        frm.set_df_property("openai_compatible_api_key", "description", __("Encrypted key for the configured Dinext AI connections."));
        frm.set_df_property("enable_rag_reranker", "description", __("Used by standalone Document Management search."));
        frm.set_df_property("rag_reranker_model", "description", __("Used by standalone Document Management search."));
        frm.set_df_property("enable_semantic_search", "description", __("Enable vector search in Dinext. Document chat can use text search when vector search is disabled."));
        if (frappe.user.has_role("System Manager") && frm.doc.enable_semantic_search) {
            frm.add_custom_button(__("Rebuild Dinext Document Index"), async () => {
                await frappe.call({ method: "dinext_dms.semantic.enqueue_rebuild_index", type: "POST" });
                frappe.show_alert({ message: __("RAG rebuild queued"), indicator: "blue" });
            }, __("Maintenance"));
        }
        frm.set_df_property(
            "ingestion_default_owner",
            "description",
            __("Select an enabled Dinext DMS editor with access to the ingestion category and a default company.")
        );
        const rules = frm.fields_dict.custom_dinext_field_version_rules;
        if (!rules) return;
        const [fields] = await Promise.all([
            frappe.call({
                method: "dinext_dms.document_fields.get_field_version_choices",
                type: "GET",
            }).then(({ message }) => message),
            frappe.model.with_doctype("Document"),
        ]);
        const options = fields.map(value => ({
            value,
            label: value === "*"
                ? __("All Other Fields")
                : __(frappe.meta.get_docfield("Document", value)?.label || value, null, "Document"),
        }));
        const labels = new Map(options.map(({ value, label }) => [value, label]));
        rules.grid.update_docfield_property("fieldname", "options", ["", ...options]);
        rules.grid.update_docfield_property("fieldname", "formatter", value =>
            frappe.utils.escape_html(labels.get(value) || value || ""));
    },
});
