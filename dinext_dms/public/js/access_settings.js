(() => {
	const levels = { read: () => __("View Only"), full: () => __("Full Access") };
	const subjects = {
		roles: { doctype: "Role", label: () => __("Roles"), placeholder: () => __("Search roles") },
		departments: {
			doctype: "Department", label: () => __("Departments"), placeholder: () => __("Search departments"),
		},
	};
	const keys = Object.keys(levels).flatMap(level => Object.keys(subjects).map(subject => level + "_" + subject));

	function registerPicker() {
		const controls = frappe.ui.form;
		if (controls.ControlDMSAccessSubjects) return;
		controls.ControlDMSAccessSubjects = class extends controls.ControlMultiSelectPills {
			make_input() {
				super.make_input();
				this.$input.attr("aria-label", this.df.accessible_label);
				this.$input.on("keypress", event => {
					if (event.key === "Enter") event.stopImmediatePropagation();
				});
				this.$input_area.on("click", ".tb-selected-value", event => {
					if (!$(event.target).closest(".btn-remove").length) {
						$(event.currentTarget).find(".btn-remove").trigger("click");
					}
					this.input.focus();
				});
			}


			get_data() {
				const input = this.input;
				if (input && input === input.ownerDocument.activeElement) {
					this.lookupSubjects ||= frappe.utils.debounce(async text => {
						const options = await this.df.get_data(text);
						if (input.isConnected && input === input.ownerDocument.activeElement && input.value === text) {
							this.set_data(options);
						}
					}, 150);
					this.lookupSubjects(input.value);
				}
				return this._data || [];
			}

			parse(value) {
				if (typeof value === "string" && value && !(this._data || []).some(option => option.value === value)) {
					return this.rows || [];
				}
				return super.parse(value);
			}

			get_pill_html(value) {
				const pill = $(super.get_pill_html(value));
				const label = pill.find(".btn-link-to-form").text();
				return pill.attr({ type: "button", "aria-label": __("Remove {0}", [label]) })[0].outerHTML;
			}
		};
	}

	function fields(values, { lookup = frappe.db.get_link_options.bind(frappe.db), change, dependsOn } = {}) {
		registerPicker();
		const result = [];
		for (const [level, title] of Object.entries(levels)) {
			result.push({
				fieldname: level + "_access_section", fieldtype: "Section Break", label: title(), depends_on: dependsOn,
			});
			for (const [subject, { doctype, label, placeholder }] of Object.entries(subjects)) {
				if (subject === "departments") result.push({ fieldtype: "Column Break" });
				const fieldname = level + "_" + subject;
				result.push({
					fieldname, fieldtype: "DMSAccessSubjects", label: label(), placeholder: placeholder(),
					accessible_label: title() + " · " + label(),
					default: [...(values[fieldname] || [])], depends_on: dependsOn, onchange: change,
					async get_data(text) {
						try {
							const options = await lookup(doctype, text);
							const escape = frappe.utils.escape_html;
							return (options || []).map(({ value, label }) => ({ value, label: escape(label || value) }));
						} catch {
							return [];
						}
					},
				});
			}
		}
		return result;
	}

	function assignments(values) {
		return Object.fromEntries(keys.map(key => [key, [...(values[key] || [])]]));
	}

	function check(values) {
		for (const key of Object.keys(subjects)) {
			const full = new Set(values["full_" + key]);
			if (values["read_" + key].some(value => full.has(value))) {
				frappe.msgprint(__("Choose one access level per role or department."));
				return false;
			}
		}
		return true;
	}

	function summary(values) {
		const escape = frappe.utils.escape_html;
		return Object.entries(levels).map(([level, title]) => {
			const details = Object.entries(subjects).map(([subject, { label }]) => {
				const selections = values?.[level + "_" + subject] || [];
				return selections.length
					? "<dt>" + escape(label()) + "</dt><dd>" + escape(selections.join(", ")) + "</dd>" : "";
			}).join("");
			return details ? "<h5>" + escape(title()) + "</h5><dl>" + details + "</dl>" : "";
		}).join("");
	}

	function folderFields(access, lookup, editing) {
		const visible = editing ? "doc.is_dms" : "true";
		const escape = frappe.utils.escape_html;
		const source = access.source_label
			? __("Inheriting permissions from {0}.", [access.source_label])
			: __("Using the applicable parent and system permissions.");
		return [
			{ fieldtype: "Section Break", fieldname: "access_section", label: __("Permissions"),
				depends_on: "eval:" + visible },
			{ fieldtype: "Check", fieldname: "inherit", label: __("Inherit Folder Permissions"),
				default: Number(access.inherit), depends_on: "eval:" + visible },
			{ fieldtype: "HTML", fieldname: "inherited_permissions", depends_on: "eval:" + visible + " && doc.inherit",
				options: '<div class="dms-inherited-permissions"><p>' + escape(source) + "</p>"
					+ summary(access.inherited) + "</div>" },
			...fields(access.assignments, { lookup, dependsOn: "eval:" + visible + " && !doc.inherit" }),
		];
	}

	frappe.provide("frappe.dinext_dms");
	frappe.dinext_dms.accessSettings = { fields, assignments, check, summary, folderFields };
})();
