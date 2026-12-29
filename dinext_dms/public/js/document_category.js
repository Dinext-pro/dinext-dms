frappe.ui.form.on("Document Category", {
	custom_dinext_category_access(frm) {
		const settings = frappe.dinext_dms.accessSettings;
		const fields = {
			roles: ["role", "roles_with_access", "custom_dinext_full_roles"],
			departments: ["department", "departments_with_access", "custom_dinext_full_departments"],
		};
		const presets = {};
		for (const [group, [key, all, full]] of Object.entries(fields)) {
			presets["full_" + group] = (frm.doc[full] || []).map(item => item[key]);
			const fullSet = new Set(presets["full_" + group]);
			presets["read_" + group] = (frm.doc[all] || []).map(item => item[key]).filter(value => !fullSet.has(value));
		}
		const dialog = new frappe.ui.Dialog({
			title: __("Configure Category Permissions"),
			fields: settings.fields(presets),
			primary_action_label: __("Apply"),
			async primary_action(values) {
				const assignments = settings.assignments(values);
				if (!settings.check(assignments)) return;
				for (const [group, [key, all, full]] of Object.entries(fields)) {
					await frm.set_value(full, assignments["full_" + group].map(value => ({ [key]: value })));
					await frm.set_value(all, [...assignments["read_" + group], ...assignments["full_" + group]]
						.map(value => ({ [key]: value })));
				}
				dialog.hide();
			},
		});
		dialog.show();
	},
	async refresh(frm) {
		const canWrite = frm.is_new() || frm.perm?.some(permission => permission.write && !permission.permlevel);
		for (const key of ["roles_with_access", "departments_with_access"]) {
			if (frm.fields_dict[key]) frm.set_df_property(key, "read_only", 1);
		}
		frm.toggle_display("custom_dinext_category_access", Boolean(canWrite));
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
