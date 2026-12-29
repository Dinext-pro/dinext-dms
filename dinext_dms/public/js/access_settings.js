(() => {
	const dimensions = {
		read_roles: ["Role", () => __("Roles with View Access")],
		read_departments: ["Department", () => __("Departments with View Access")],
		full_roles: ["Role", () => __("Roles with Full Access")],
		full_departments: ["Department", () => __("Departments with Full Access")],
	};

	function fields(assignments = {}, options = {}) {
		return Object.entries(dimensions).map(([fieldname, [doctype, label]]) => ({
			fieldname,
			label: label(),
			fieldtype: "MultiSelectList",
			get_data: text => options.lookup
				? options.lookup(doctype, text)
				: frappe.db.get_link_options(doctype, text),
			default: assignments[fieldname] || [],
			...(options.inheritable ? { depends_on: "eval:!doc.inherit" } : {}),
		}));
	}

	function assignments(values) {
		return Object.fromEntries(Object.keys(dimensions).map(key => [key, values[key] || []]));
	}

	function check(values) {
		for (const key of ["roles", "departments"]) {
			const full = new Set(values["full_" + key]);
			if (values["read_" + key].some(value => full.has(value))) {
				frappe.msgprint(__("Choose one access level per role or department."));
				return false;
			}
		}
		return true;
	}

	function folderFields(access, lookup) {
		const escape = frappe.utils.escape_html;
		const source = access.source_label
			? __("Inheriting permissions from {0}.", [access.source_label])
			: __("Using the applicable parent and system permissions.");
		const list = Object.entries(dimensions).map(([name, [, label]]) => {
			const values = access.inherited?.[name] || [];
			return values.length ? "<dt>" + escape(label()) + "</dt><dd>" + escape(values.join(", ")) + "</dd>" : "";
		}).join("");
		return [
			{ fieldtype: "Section Break", fieldname: "access_section", label: __("Permissions") },
			{ fieldtype: "Check", fieldname: "inherit", label: __("Inherit Folder Permissions"),
				default: Number(access.inherit) },
			{ fieldtype: "HTML", fieldname: "inherited_permissions", depends_on: "eval:doc.inherit",
				options: "<p>" + escape(source) + "</p><dl>" + list + "</dl>" },
			...fields(access.assignments, { inheritable: true, lookup }),
		];
	}

	frappe.provide("frappe.dinext_dms");
	frappe.dinext_dms.accessSettings = { fields, assignments, check, folderFields };
})();
