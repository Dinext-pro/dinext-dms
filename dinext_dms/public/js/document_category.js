frappe.ui.form.on("Document Category", {
	async refresh(frm) {
		const rules = frm.fields_dict.custom_dinext_field_rules;
		if (!rules) return;
		await frappe.model.with_doctype("Document");
		const nonvalues = new Set([...frappe.model.no_value_type, "Password", "Attach", "Attach Image"]);
		const fields = frappe.get_meta("Document").fields.filter(field => field.fieldname
			&& (!nonvalues.has(field.fieldtype) || frappe.model.table_fields.includes(field.fieldtype))
			&& !field.fieldname.startsWith("custom_primary_"));
		const options = fields.map(({ fieldname, label }) => ({
			value: fieldname,
			label: __(label || fieldname, null, "Document"),
		}));
		const labels = new Map(options.map(({ value, label }) => [value, label]));
		rules.grid.update_docfield_property("fieldname", "options", ["", ...options]);
		rules.grid.update_docfield_property("fieldname", "formatter", value =>
			frappe.utils.escape_html(labels.get(value) || value || ""));
	},
});
