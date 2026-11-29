(() => {
	frappe.provide("frappe.dinext_dms");
	const endpoints = "dinext_dms.target_picker.";
	const guarded = new WeakSet();

	function typeField(fieldname, label, properties = {}, purpose = "link") {
		const related = ["filter", "trash_filter"].includes(purpose);
		return {
			fieldtype: "Link", fieldname, label, options: "DocType",
			only_select: 1, ignore_link_validation: 1,
			filter_description: related ? __("Types with related DMS documents") : undefined,
			get_query: () => ({
				query: endpoints + "search_types", translate_values: false,
				...(related ? { filters: { purpose } } : {}),
			}),
			...properties,
		};
	}

	function recordField(fieldname, label, doctype, purpose = "link", properties = {}) {
		return {
			fieldtype: "Link", fieldname, label, options: doctype,
			only_select: 1, ignore_link_validation: 1,
			filter_description: ["read", "filter", "trash_filter"].includes(purpose) ? __("Records you can read") : __("Records you can link"),
			get_query: () => ({ query: endpoints + "search_records", filters: { purpose }, translate_values: false }),
			...properties,
		};
	}

	function guardSuggestions(record) {
		const dropdown = record.awesomplete;
		if (!dropdown || guarded.has(dropdown)) return;
		guarded.add(dropdown);
		const filter = dropdown.filter;
		dropdown.filter = function (item, input) {
			// The shared Link control can receive a result after its options have changed.
			const results = record.$input.cache[record.get_options()]?.[record.$input.val()];
			return this._list === results && filter.call(this, item, input);
		};
	}

	function fields({ typeName, typeLabel, recordName, recordLabel, required = false, purpose = "link" }) {
		return [
			typeField(typeName, typeLabel, {
				reqd: required ? 1 : 0,
				onchange() {
					const doctype = this.get_value() || "";
					const record = this.layout.get_field(recordName);
					if (record.df.options === doctype) return;
					guardSuggestions(record);
					record.df.options = doctype;
					record.title_value_map = Object.create(null);
					if (record.awesomplete) {
						record.awesomplete.close();
						record.awesomplete.list = [];
					}
					if (record.$link) record.hide_link_and_clear_buttons();
					return this.layout.set_value(recordName, "");
				},
			}, purpose),
			recordField(recordName, recordLabel, "", purpose, {
				depends_on: "eval:doc." + typeName,
				reqd: required ? 1 : 0,
			}),
		];
	}

	frappe.dinext_dms.targetPicker = { typeField, recordField, fields };
})();
