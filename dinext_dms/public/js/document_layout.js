(() => {
	const doctype = "Document";
	const preview = "dms_preview";
	const structures = new Set(["Tab Break", "Section Break", "Column Break"]);
	const dedicatedDetails = new Set(["party_type", "party_name", "tags"]);
	const approverFields = ["custom_dinext_approval_users", "custom_dinext_approval_groups", "custom_dinext_approval_departments"];
	const checklistTab = "dms_checklists";
	const canInlineEdit = payload => Boolean(
		payload?.checklists?.summary.can_edit || payload?.editable.some(key => !dedicatedDetails.has(key))
	);
	const preparedScripts = new WeakSet();

	async function metadata(payload) {
		await frappe.model.with_doctype(doctype);
		if (payload.checklists) {
			await frappe.require(["/assets/dinext_common/js/checklists.js", "/assets/dinext_common/css/checklists.css"]);
			await window.dinext.checklists.loadItemMeta();
		}
		return frappe.get_meta(doctype);
	}

	function layoutFields(payload, editing, withPreview, meta) {
		const readable = new Set(payload.fields);
		const writable = new Set(payload.editable);
		const definitions = frappe.meta.sort_docfields(frappe.meta.docfield_map[doctype]);
		const fields = definitions.filter(df => structures.has(df.fieldtype) || (readable.has(df.fieldname)
			&& (!withPreview || !dedicatedDetails.has(df.fieldname)))).map(df => {
			const rule = payload.rules[df.fieldname];
			const field = { ...df, parent: doctype };
			if (rule?.show) field.hidden = 0;
			if (rule?.required) field.reqd = 1;
			if (editing && payload.provider === "dinext_dms" && df.fieldname === "folder") {
				field.only_select = 1;
				field.ignore_link_validation = 1;
				field.get_query = () => ({ query: frappe.dinext_dms.documentCard.folderQuery, filters: { writable_only: 1 } });
			}
			if (editing && writable.has(df.fieldname)) {
				// Frappe makes virtual fields read-only. This layout saves projected values through DMS.
				field.is_virtual = 0;
			} else {
				field.read_only = 1;
			}
			if (withPreview && df.fieldname === "status") {
				field.formatter = value => {
					if (!value) return "";
					const state = meta.states?.find(({ title }) => title === value);
					const color = frappe.utils.escape_html(frappe.scrub(state?.color || "Gray", "-"));
					const label = frappe.utils.escape_html(__(value, null, doctype));
					return '<span class="indicator-pill no-indicator-dot ' + color + '">' + label + '</span>';
				};
			}
			if (withPreview && ["description", "ocr_content", ...approverFields].includes(df.fieldname)) {
				// Keep the available tabs visible even when the revision has no value.
				field.get_status = control => frappe.perm.get_field_display_status(control.df, control.doc, control.perm);
			}
			if (df.fieldname === "versions" && withPreview) {
				field.fieldtype = "HTML";
				field.options = "";
			}
			return field;
		});
		if (!withPreview) return fields;
		const start = [
			{ fieldtype: "Tab Break", fieldname: preview, label: __("Preview"), parent: doctype },
			{ fieldtype: "HTML", fieldname: "dms_preview_slot", parent: doctype, options: "<div></div>" },
		];
		const details = fields.find(df => df.fieldname === "tab_details" && !Number(df.hidden));
		const fallback = { fieldtype: "Tab Break", fieldname: "dms_details", label: __("Details"), parent: doctype };
		if (!details || fields[0]?.fieldtype !== "Tab Break") start.push(fallback);
		const consoleFields = start.concat(fields);
		const detailsIndex = consoleFields.indexOf(details || fallback);
		const nextTab = consoleFields.findIndex((df, index) => index > detailsIndex && df.fieldtype === "Tab Break");
		consoleFields.splice(nextTab === -1 ? consoleFields.length : nextTab, 0,
			{ fieldtype: "Section Break", fieldname: "dms_details_section", parent: doctype },
			{ fieldtype: "HTML", fieldname: "dms_details_slot", parent: doctype, options: "<div></div>" },
		);
		if (payload.checklists) {
			if (payload.checklists.has_history || payload.checklists.lists.length ||
				(editing && !withPreview && payload.checklists.summary.can_add)) {
				const detailsEnd = consoleFields.findIndex(field => field.fieldname === "dms_details_slot") + 1;
				consoleFields.splice(detailsEnd, 0, {
					fieldtype: "HTML", fieldname: "dms_checklist_commands", parent: doctype,
				});
			}
			consoleFields.push(
				{ fieldtype: "Tab Break", fieldname: checklistTab, label: __("Checklists"), parent: doctype,
					hidden: Number(!payload.checklists.lists.length) },
				{ fieldtype: "HTML", fieldname: "dms_checklist_editor", parent: doctype },
			);
		}
		return consoleFields;
	}

	class DocumentLayout extends frappe.ui.form.Layout {
		init_field(df, parent, render) {
			const control = super.init_field(df, parent, render);
			if (this.inlineEditing && ["Date", "Datetime"].includes(df.fieldtype)) {
				const options = control.get_df_options() || {};
				control.df.options = {
					...options,
					classes: [options.classes, "dms-inline-datepicker"].filter(Boolean).join(" "),
				};
			}
			return control;
		}

		setup_tooltip_events() {
			// The Desk tooltip installs document-wide listeners for a long-lived form.
		}

		setup_events() {
			this.tab_link_container.on("click", "[role=tab]", event => {
				event.preventDefault();
				event.stopPropagation();
				this.activate(this.tabs.find(tab => tab.df.fieldname === event.currentTarget.dataset.fieldname));
			});
			this.tab_link_container.on("keydown", "[role=tab]", event => {
				const tabs = [...this.tab_link_container.find(":scope > li:not(.hide) [role=tab]")];
				const index = tabs.indexOf(event.currentTarget);
				const next = {
					ArrowLeft: (index + tabs.length - 1) % tabs.length,
					ArrowRight: (index + 1) % tabs.length,
					Home: 0,
					End: tabs.length - 1,
				}[event.key];
				if (next == null || !tabs[next]) return;
				event.preventDefault();
				tabs[next].focus();
				tabs[next].click();
			});
		}

		activate(selected) {
			if (!selected || selected.hidden) return;
			for (const tab of this.tabs) {
				const active = tab === selected;
				tab.wrapper.toggleClass("active", active);
				tab.tab_link.find("[role=tab]").toggleClass("active", active)
					.attr({ "aria-selected": String(active), tabindex: active ? 0 : -1 });
			}
			this.frm.set_active_tab(selected);
		}

		set_tab_as_active() {
			const active = this.frm.get_active_tab();
			const selected = active && !active.hidden ? active : this.tabs.find(tab => !tab.hidden);
			this.activate(selected);
		}


		attach_doc_and_docfields(refresh) {
			for (const field of this.fields_list) {
				field.doc = this.doc;
				field.doctype = this.doc.doctype;
				field.docname = this.doc.name;
				if (refresh) field.refresh?.();
			}
		}

		evaluate_depends_on_value(expression) {
			if (typeof expression !== "string" || !expression.startsWith("fn:")) {
				return super.evaluate_depends_on_value(expression);
			}
			const method = expression.slice(3);
			const form = this.frm;
			const handlers = form.script_manager.get_handlers(method, doctype);
			const values = handlers.new_style.map(handler => handler(form, doctype, form.docname));
			for (const name of handlers.old_style) {
				values.push(form.cscript[name](form.doc, doctype, form.docname));
			}
			return Boolean(values.findLast(value => typeof value === "boolean" || typeof value === "number"));
		}

		set_dependant_property(expression, fieldname, property) {
			const field = this.fields_dict[fieldname];
			if (!field) return;
			const initial = this.constraints.get(fieldname);
			const required = property === "reqd" && initial?.categoryRequired;
			const readOnly = property === "read_only" && initial?.readOnly;
			const value = Number(required || readOnly || Boolean(this.evaluate_depends_on_value(expression)));
			if (field.df[property] !== value) {
				field.df[property] = value;
				field.refresh();
			}
		}
	}

	function canUse(field) {
		return field && !field.df.hidden && !field.df.hidden_due_to_dependency
			&& !field.tab?.is_hidden()
			&& !field.section?.df?.hidden && !field.section?.df?.hidden_due_to_dependency;
	}

	function valuesForLayout(fields, values, name) {
		const copy = frappe.utils.deep_clone(values);
		for (const field of fields) {
			if (!frappe.model.table_fields.includes(field.fieldtype)) continue;
			const rows = copy[field.fieldname] || [];
			copy[field.fieldname] = rows.map((row, index) => ({
				...row, name: frappe.utils.get_random(10), doctype: field.options, parent: name,
				parenttype: doctype, parentfield: field.fieldname, idx: index + 1, docstatus: 0,
			}));
		}
		return copy;
	}

	function showVersions(layout, versions, openVersion) {
		const target = layout.fields_dict.versions?.$wrapper?.get(0);
		if (!target) return;
		const list = document.createElement("div");
		list.className = "dms-card-versions";
		for (const version of versions) {
			const row = document.createElement("button");
			row.type = "button";
			row.className = "btn btn-default";
			row.textContent = version.label;
			row.addEventListener("click", () => openVersion(version.name));
			list.append(row);
		}
		target.append(list);
	}

	function mount(parent, meta, payload, options = {}) {
		const {
			editing = false, withPreview = false, active, onTab, versions = [], openVersion, preparedChecklist,
		} = options;
		let onChanges = options.onChanges;
		let checklistChanges = null;
		if (preparedChecklist) {
			const { list, items } = preparedChecklist;
			const { checklists } = payload;
			checklistChanges = {
				lists: [...checklists.lists, list],
				items: [...checklists.items, ...items],
			};
			payload = { ...payload, checklists: { ...checklists, ...checklistChanges } };
		}
		let checklistEditor;
		let changesFrame = null;

		function notifyChanges() {
			if (!onChanges || changesFrame !== null) return;
			changesFrame = requestAnimationFrame(() => {
				changesFrame = null;
				onChanges?.(changes(false));
			});
		}
		const fields = layoutFields(payload, editing, withPreview, meta);
		const name = "dms-local-" + frappe.utils.get_random(12);
		const doc = { ...valuesForLayout(fields, payload.values, name), doctype, name, docstatus: 0 };
		if (payload.provider) doc.custom_document_management_provider = payload.provider;
		frappe.model.sync(doc);
		frappe.meta.make_docfield_copy_for(doctype, name, fields);
		for (const field of fields) {
			const columns = payload.table_columns?.[field.fieldname];
			if (!columns || !frappe.model.table_fields.includes(field.fieldtype)) continue;
			const definitions = frappe.meta.get_docfields(field.options).map(df => {
				const column = { ...df };
				if (!columns.read.includes(df.fieldname)) {
					Object.assign(column, { hidden: 1, depends_on: null });
				}
				if (!editing || !columns.edit.includes(df.fieldname)) {
					Object.assign(column, { read_only: 1, read_only_depends_on: null });
				}
				return column;
			});
			frappe.meta.make_docfield_copy_for(field.options, name, definitions);
		}

		const form = new frappe.ui.form.Form(doctype, parent);
		form.doc = doc;
		form.docname = name;
		form.perm = frappe.perm.get_perm(doctype);
		// Server-projected fields already carry their operation and permlevel checks.
		// The controls still need per-level entries for layout elements and grid columns.
		if (frappe.session.user === "Administrator" || options.creating) {
			for (const df of fields) {
				const level = df.permlevel || 0;
				form.perm[level] = { ...form.perm[level], read: 1, write: 1 };
			}
		}
		let selected;
		form.get_active_tab = () => selected;
		form.set_active_tab = tab => {
			if (selected?.df.fieldname === checklistTab && tab.df.fieldname !== checklistTab) {
				void checklistEditor?.closeRowForm?.();
			}
			selected = tab;
			onTab?.(tab.df.fieldname);
		};
		const layout = new DocumentLayout({ parent, fields, doctype, doc, frm: form, inlineEditing: editing && withPreview });
		layout.constraints = new Map(fields.map(df => [df.fieldname, {
			readOnly: Boolean(df.read_only),
			categoryRequired: Boolean(payload.rules[df.fieldname]?.required),
		}]));
		form.layout = layout;
		form.fields = layout.fields_list;
		form.fields_dict = layout.fields_dict;
		form.wrapper = parent;
		form.script_manager = new frappe.ui.form.ScriptManager({ frm: form });
		if (!preparedScripts.has(meta)) {
			form.script_manager.setup();
			preparedScripts.add(meta);
		}
		form.refresh_field = name => layout.fields_dict[name]?.refresh();
		form.dirty = notifyChanges;
		form.set_df_property = (field, key, value) => {
			const control = layout.fields_dict[field];
			if (control) {
				control.df[key] = value;
				control.refresh();
			}
		};

		function refreshDependencies() {
			layout.refresh_dependency();
			layout.refresh_sections();
		}
		if (editing) {
			for (const df of fields) {
				if (structures.has(df.fieldtype)) continue;
				df.change = () => {
					refreshDependencies();
					notifyChanges();
				};
			}
		}
		layout.make();
		for (const tab of layout.tabs) {
			const id = name + "-" + tab.df.fieldname;
			tab.tab_link.find("[role=tab]").attr({ id: id + "-tab", href: "#" + id, "aria-controls": id });
			tab.wrapper.attr({ id, "aria-labelledby": id + "-tab" });
			if (tab.df.fieldname === preview) tab.wrapper.addClass("dms-preview-placeholder");
		}
		function editableFields() {
			return payload.editable.map(key => layout.fields_dict[key])
				.filter(field => canUse(field) && !field.df.read_only);
		}

		function fieldValue(field) {
			if (field.quill?.getLength() === 1) return null;
			const value = field.get_value();
			if (!frappe.model.table_fields.includes(field.df.fieldtype)) return value;
			const keys = payload.table_columns?.[field.df.fieldname]?.edit || [];
			return (value || []).map(row => ({
				...(row._row_id ? { _row_id: row._row_id } : {}),
				...Object.fromEntries(keys.filter(key => row[key] !== undefined).map(key => [key, row[key]])),
			}));
		}

		layout.refresh();
		if (layout.fields_dict.dms_checklist_editor && payload.checklists) {
			const detail = payload.checklists;
			const checklistAPI = window.dinext.checklists;
			const section = layout.tabs.find(tab => tab.df.fieldname === checklistTab);
			checklistEditor = new checklistAPI.Editor(
				layout.fields_dict.dms_checklist_editor.$wrapper, detail.target,
				{ ...detail, summary: {
					...detail.summary,
					can_add: editing && detail.summary.can_add,
					can_edit: editing && detail.summary.can_edit,
				}},
				data => {
					checklistChanges = data;
					const hidden = Number(!data.lists.length);
					if (section.df.hidden !== hidden) {
						section.df.hidden = hidden;
						layout.refresh_tabs();
						layout.activate(hidden ? layout.tabs.find(tab => !tab.hidden) : section);
					}
					notifyChanges();
				},
				{ showAdd: !withPreview, inlineRowForm: editing && withPreview },
			);
			const commands = layout.fields_dict.dms_checklist_commands?.$wrapper.addClass("dms-checklist-commands");
			if (commands) {
				if (!withPreview && checklistEditor.canAdd) {
					checklistAPI.iconAction(commands, __("Add Checklist"), "add", () => checklistEditor.add());
				}
				if (detail.has_history || detail.lists.length) {
					checklistAPI.iconAction(commands, __("Checklist History"), "calendar",
						() => checklistAPI.showHistory(detail.target));
				}
			}
		}
		const initialValues = { ...payload.values };
		if (editing) {
			// Frappe formats values such as rich text when rendering an input.
			for (const field of editableFields()) initialValues[field.df.fieldname] = fieldValue(field);
		}
		const visibleTabs = layout.tabs.filter(tab => !tab.hidden);
		const requestedTab = preparedChecklist ? checklistTab : active;
		let initialTab = visibleTabs.find(tab => tab.df.fieldname === requestedTab);
		if (editing && withPreview) {
			const editableTabs = new Set(editableFields().map(field => field.tab));
			if (payload.checklists?.summary.can_edit) editableTabs.add(layout.tabs.find(tab => tab.df.fieldname === checklistTab));
			if (!editableTabs.has(initialTab)) initialTab = visibleTabs.find(tab => editableTabs.has(tab));
		}
		layout.activate(initialTab || visibleTabs[0]);
		if (withPreview) showVersions(layout, versions, openVersion);
		if (onChanges) layout.wrapper.on("input change", notifyChanges);

		function changes(validate = true) {
			refreshDependencies();
			const changed = {};
			const missing = [];
			for (const field of editableFields()) {
				const key = field.df.fieldname;
				const value = fieldValue(field);
				if (validate && field.df.reqd && (value == null || value === "" || Array.isArray(value) && !value.length)) {
					missing.push(field);
				}
				const previous = initialValues[key];
				const normalized = data => data === "" || data == null ? null : data;
				if (JSON.stringify(normalized(value)) !== JSON.stringify(normalized(previous))) changed[key] = normalized(value);
			}
			if (validate && withPreview) layout.show_message();
			if (missing.length) {
				const labels = missing.map(field => __(field.df.label));
				const message = __("Fill in {0}.", [labels.join(", ")]);
				if (withPreview) {
					layout.activate(missing[0].tab);
					layout.show_message(frappe.utils.escape_html(message), "red");
					missing[0].set_focus();
				} else {
					frappe.msgprint({ title: __("Missing Values Required"), message });
				}
				return null;
			}
			if (checklistChanges) changed.dinext_checklist_changes = checklistChanges;
			return changed;
		}

		return {
			detailsHost: layout.fields_dict.dms_details_slot?.$wrapper.get(0),
			addChecklist: () => checklistEditor?.canAdd && checklistEditor.add(),
			async prepareChecklistChanges() {
				if (await checklistEditor?.prepareSave?.() === false) {
					layout.activate(layout.tabs.find(tab => tab.df.fieldname === checklistTab));
					return null;
				}
				return checklistChanges ? { dinext_checklist_changes: checklistChanges } : {};
			},
			changes,
			hasChanges: () => checklistEditor?.hasPendingChanges?.() || Object.keys(changes(false)).length > 0,
			destroy() {
				onChanges = null;
				if (changesFrame !== null) cancelAnimationFrame(changesFrame);
				checklistEditor?.destroy?.();
				for (const control of layout.fields_list) control.datepicker?.destroy?.();
				for (const field of fields) {
					if (!frappe.model.table_fields.includes(field.fieldtype)) continue;
					for (const row of doc[field.fieldname] || []) {
						delete locals[row.doctype]?.[row.name];
						delete frappe.meta.docfield_copy[row.doctype]?.[row.name];
					}
					delete frappe.meta.docfield_copy[field.options]?.[name];
				}
				delete locals[doctype]?.[name];
				delete frappe.meta.docfield_copy[doctype]?.[name];
				layout.wrapper.remove();
			},
		};
	}

	async function edit(payload, active, submit, creating = false) {
		const meta = await metadata(payload);
		let layout;
		const dialog = new frappe.ui.Dialog({
			title: creating ? __("Document Details") : __("Edit"),
			size: "extra-large",
			fields: [{ fieldname: "document_fields", fieldtype: "HTML" }],
			primary_action_label: __("Save"),
			primary_action: async () => {
				const values = layout.changes();
				if (!values) return;
				dialog.disable_primary_action();
				try {
					await submit(values);
					dialog.hide();
				} catch (error) {
					if (!error?.responseJSON) frappe.dinext_dms.documentCard.showError();
				} finally {
					dialog.enable_primary_action();
				}
			},
			on_hide: () => layout?.destroy(),
		});
		dialog.$wrapper.addClass("dms-document-editor");
		layout = mount(dialog.fields_dict.document_fields.$wrapper.get(0), meta, payload, {
			editing: true, active, creating,
		});
		dialog.show();
	}

	frappe.provide("frappe.dinext_dms");
	frappe.dinext_dms.documentLayout = { metadata, mount, edit, canInlineEdit };
})();
