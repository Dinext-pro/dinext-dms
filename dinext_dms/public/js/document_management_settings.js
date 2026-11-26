frappe.ui.form.on("Document Management Settings", {
    refresh(frm) {
        frm.set_df_property(
            "ingestion_default_owner",
            "description",
            __("Select an enabled Dinext DMS editor with access to the ingestion category and a default company.")
        );
    },
});
