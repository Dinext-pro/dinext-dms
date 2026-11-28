frappe.ui.form.on("Document Category", {
	async refresh(frm) {
		const rules = frm.fields_dict.custom_dinext_field_rules;
		if (!rules) return;
		await frappe.model.with_doctype("Document");
		const nonvalues = new Set([...frappe.model.no_value_type, "Password", "Attach", "Attach Image"]);
		const fields = frappe.get_meta("Document").fields.filter(field => field.fieldname
			&& (!nonvalues.has(field.fieldtype) || frappe.model.table_fields.includes(field.fieldtype))
			&& !field.fieldname.startsWith("custom_primary_"));
		rules.grid.update_docfield_property("fieldname", "options", fields.map(field => field.fieldname).join("\n"));
	},
});
