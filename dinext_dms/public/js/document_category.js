(() => {
	const fieldGroups = {
		roles: ["role", "roles_with_access", "custom_dinext_full_roles"],
		departments: ["department", "departments_with_access", "custom_dinext_full_departments"],
	};
	const drafts = new WeakMap();

	function savedAssignments(doc) {
		const values = {};
		for (const [group, [key, all, full]] of Object.entries(fieldGroups)) {
			const fullValues = (doc[full] || []).map(row => row[key]);
			const fullSet = new Set(fullValues);
			values["full_" + group] = fullValues;
			values["read_" + group] = (doc[all] || []).map(row => row[key]).filter(value => !fullSet.has(value));
		}
		return values;
	}

	function renderAccess(frm) {
		const slot = frm.fields_dict.custom_dinext_category_access;
		if (slot?.df.fieldtype !== "HTML") return;
		for (const [, all] of Object.values(fieldGroups)) frm.toggle_display(all, false);
		const settings = frappe.dinext_dms.accessSettings;
		const canEdit = slot.get_status() === "Write" && !frm.read_only && (!frm.is_new() || frm.perm?.[0]?.create);
		if (!canEdit) {
			slot.html(settings.summary(savedAssignments(frm.doc)) || frappe.utils.escape_html(__("No access assignments.")));
			return;
		}

		let draft = drafts.get(frm.doc);
		if (draft?.modified === frm.doc.modified && draft?.root?.parentNode === slot.wrapper) return;
		if (!draft || draft.modified !== frm.doc.modified) {
			draft = { modified: frm.doc.modified, values: savedAssignments(frm.doc) };
			drafts.set(frm.doc, draft);
		}
		const root = $('<div class="dms-category-permissions">').appendTo(slot.$wrapper.empty());
		draft.root = root[0];
		new frappe.ui.FieldGroup({
			body: root,
			no_submit_on_enter: true,
			fields: settings.fields(draft.values, {
				lookup: (doctype, text) => frappe.call({
					method: "dinext_dms.scope_access.get_category_access_subjects",
					type: "GET",
					args: { doctype, text, category: frm.is_new() ? "" : frm.doc.name },
				}).then(({ message }) => message),
				change() {
					const key = this.df.fieldname;
					const values = this.get_value();
					if (JSON.stringify(values) === JSON.stringify(draft.values[key])) return;
					draft.values[key] = [...values];
					frm.dirty();
				},
			}),
		}).make();
	}

	function writeAssignments(frm) {
		const draft = drafts.get(frm.doc);
		if (!draft || draft.modified !== frm.doc.modified) return;
		if (!frappe.dinext_dms.accessSettings.check(draft.values)) {
			frappe.validated = false;
			return;
		}
		const changes = {};
		function setIfChanged(field, key, values) {
			const rows = frm.doc[field] || [];
			const existing = new Map(rows.map(row => [row[key], row]));
			if (existing.size !== values.length || values.some(value => !existing.has(value))) {
				changes[field] = values.map(value => existing.get(value) || { [key]: value });
			}
		}
		for (const [group, [key, all, full]] of Object.entries(fieldGroups)) {
			const readValues = draft.values["read_" + group];
			const fullValues = draft.values["full_" + group];
			setIfChanged(all, key, [...readValues, ...fullValues]);
			setIfChanged(full, key, fullValues);
		}
		return frm.set_value(changes);
	}

	frappe.ui.form.on("Document Category", {
		validate: writeAssignments,
		async refresh(frm) {
			renderAccess(frm);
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
})();
