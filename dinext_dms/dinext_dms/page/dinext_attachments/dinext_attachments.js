(() => {
	const endpoint = "/api/method/dinext_dms.attachments.";
	const translationContext = "Dinext Attachment Registration";

	async function request(method, args = {}, type = "GET") {
		let response;
		if (type === "GET") {
			const params = new URLSearchParams(Object.entries(args).map(([key, value]) =>
				[key, typeof value === "object" ? JSON.stringify(value) : value]));
			response = await fetch(endpoint + method + "?" + params);
		} else {
			response = await fetch(endpoint + method, {
				method: "POST",
				headers: { "X-Frappe-CSRF-Token": frappe.csrf_token, "Content-Type": "application/json" },
				body: JSON.stringify(args),
			});
		}
		if (!response.ok) throw new Error(response.statusText);
		return (await response.json()).message;
	}

	function node(tag, className, text) {
		const element = document.createElement(tag);
		if (className) element.className = className;
		if (text != null) element.textContent = text;
		return element;
	}

	function button(text, action, primary = false) {
		const control = node("button", "btn btn-sm " + (primary ? "btn-primary" : "btn-default"), text);
		control.type = "button";
		control.addEventListener("click", action);
		return control;
	}

	function field(parent, name, label, control) {
		const wrapper = node("label", "dinext-attachments-field");
		wrapper.dataset.fieldname = name;
		wrapper.append(node("span", "control-label", label), control);
		control.classList.add("form-control", "input-with-feedback");
		parent.append(wrapper);
		return control;
	}

	function selectField(parent, name, label, emptyLabel, options) {
		const control = field(parent, name, label, node("select"));
		control.append(new Option(emptyLabel, ""));
		for (const [value, caption] of options) control.append(new Option(caption, value));
		return control;
	}

	function link(caption, href, newTab = false) {
		const anchor = node("a", "", caption);
		anchor.href = href;
		if (newTab) {
			anchor.target = "_blank";
			anchor.rel = "noopener noreferrer";
		}
		return anchor;
	}

	function documentLink(name) {
		const url = "/app/document-management-console?" + new URLSearchParams({ document: name });
		const anchor = link(__("Open Document"), url);
		anchor.addEventListener("click", (event) => event.stopPropagation());
		return anchor;
	}

	function sourceLabel(item) {
		return __(item.source_doctype) + " " + item.source_name;
	}

	function table(captions) {
		const viewport = node("div", "dinext-attachments-table");
		const grid = node("table");
		const heading = grid.createTHead().insertRow();
		for (const caption of captions) {
			const cell = node("th", "", caption);
			cell.scope = "col";
			heading.append(cell);
		}
		viewport.append(grid);
		return { viewport, body: grid.createTBody() };
	}

	function pill(label, color) {
		return node("span", "indicator-pill " + color, label);
	}

	class AttachmentsPage {
		constructor(wrapper) {
			this.page = frappe.ui.make_app_page({
				parent: wrapper, title: __("Dinext Attachments"), single_column: true,
			});
			this.page.set_secondary_action(__("All Documents"), () => frappe.set_route("document-management-console"));
			this.root = node("section", "dinext-attachments");
			this.page.main.get(0).append(this.root);
			this.selected = new Map();
			this.lookup = 0;
		}

		async show() {
			if (this.source) {
				if (this.rows) this.loadCandidates();
				return;
			}
			this.root.replaceChildren(node("p", "text-muted", __("Loading…")));
			try {
				[this.settings] = await Promise.all([
					request("options"),
					frappe.require(["/assets/dinext_dms/css/attachments.css", "/assets/dinext_dms/js/target_picker.js"]),
				]);
			} catch {
				this.showError(this.root, __("Attachment registration is unavailable."), () => this.show());
				return;
			}
			this.build();
		}

		build() {
			const filters = node("section", "dinext-attachments-panel");
			const label = __("Source Record Type");
			this.source = frappe.ui.form.make_control({
				parent: $(filters), render_input: true,
				df: frappe.dinext_dms.targetPicker.typeField("source_doctype", label, {
					onchange: () => {
						const doctype = this.source.get_value() || "";
						if (doctype !== this.sourceDoctype) return this.changeSource(doctype);
					},
				}),
			});
			this.source.$wrapper.addClass("dinext-attachments-source");
			this.source.$input.attr("aria-label", label);
			this.filterForm = node("form", "dinext-attachments-filter-form");
			this.filterForm.addEventListener("submit", (event) => {
				event.preventDefault();
				this.applyFilters();
			});
			filters.append(this.filterForm);

			this.results = node("section", "dinext-attachments-panel dinext-attachments-results");
			this.candidates = node("section", "dinext-attachments-panel");
			this.root.replaceChildren(filters, this.results, this.candidates);
			this.changeSource("");
		}

		async changeSource(doctype) {
			const lookup = ++this.lookup;
			this.sourceDoctype = doctype;
			this.rows = null;
			this.selected.clear();
			this.results.hidden = true;
			this.results.replaceChildren();
			this.filterForm.replaceChildren();
			this.candidates.replaceChildren();
			this.filterForm.hidden = true;
			if (!doctype) {
				this.candidates.append(node("p", "text-muted", __("Choose a source record type to find attachments.")));
				return;
			}

			this.candidates.append(node("p", "text-muted", __("Loading…")));
			let options;
			try {
				options = await request("options", { source_doctype: doctype });
			} catch {
				if (lookup === this.lookup) {
					this.showError(this.candidates, __("Attachments could not be loaded."), () => this.changeSource(doctype));
				}
				return;
			}
			if (lookup !== this.lookup) return;
			this.candidates.replaceChildren();
			this.filterForm.hidden = false;

			const fields = node("div", "dinext-attachments-filters");
			this.filterFields = new Map();
			const search = field(fields, "search", __("Attachment Name"), node("input"));
			search.type = "search";
			search.maxLength = 140;
			this.filterFields.set("search", () => search.value);
			this.addLinkFilter(fields, "record", __("Source Record"), doctype, "read");
			for (const { key, label, options: targetDoctype } of options.extra_filters) {
				this.addLinkFilter(fields, key, __(label), targetDoctype);
			}
			const from = field(fields, "from_date", __("Added From"), node("input"));
			const through = field(fields, "to_date", __("Added Through"), node("input"));
			from.type = through.type = "date";
			from.addEventListener("change", () => { through.min = from.value; });
			through.addEventListener("change", () => { from.max = through.value; });
			this.filterFields.set("from_date", () => from.value);
			this.filterFields.set("to_date", () => through.value);
			const format = selectField(fields, "format", __("File Format"), __("All Formats"),
				this.settings.formats.map((value) => [value, value.toUpperCase()]));
			this.filterFields.set("format", () => format.value);
			const apply = node("button", "btn btn-default btn-sm", __("Apply Filters"));
			apply.type = "submit";
			this.filterForm.append(fields, apply);

			const title = node("h4", "", __("Attachments", null, translationContext));
			this.summary = node("span", "text-muted");
			this.summary.setAttribute("role", "status");
			this.clearButton = button(__("Clear Selection"), () => {
				this.selected.clear();
				this.updateSelection();
			});
			this.reviewButton = button(__("Review Selection"), () => this.confirm(), true);
			const actions = node("div", "dinext-attachments-actions");
			actions.append(this.summary, this.clearButton, this.reviewButton);
			const toolbar = node("div", "dinext-attachments-toolbar");
			toolbar.append(title, actions);
			this.rows = node("div");
			this.candidates.append(toolbar, this.rows);
			this.applyFilters();
		}

		addLinkFilter(parent, name, label, target, purpose) {
			if (target) {
				const caption = frappe.utils.escape_html(label);
				const df = purpose
					? frappe.dinext_dms.targetPicker.recordField(name, caption, target, purpose)
					: { fieldtype: "Link", fieldname: name, label: caption, options: target };
				const control = frappe.ui.form.make_control({
					parent: $(parent), render_input: true, df,
				});
				control.$input.attr("aria-label", label);
				this.filterFields.set(name, () => control.get_value());
			} else {
				const input = field(parent, name, label, node("input"));
				this.filterFields.set(name, () => input.value);
			}
		}

		applyFilters() {
			this.selected.clear();
			this.activeFilters = Object.fromEntries(Array.from(this.filterFields)
				.map(([key, read]) => [key, (read() || "").trim()])
				.filter(([, value]) => value));
			this.starts = [0];
			return this.loadCandidates();
		}

		async loadCandidates() {
			const lookup = ++this.lookup;
			this.rows.replaceChildren(node("p", "text-muted", __("Loading…")));
			this.updateSelection(true);
			let response;
			try {
				response = await request("candidates", {
					source_doctype: this.sourceDoctype, filters: this.activeFilters, start: this.starts.at(-1),
				});
			} catch {
				if (lookup === this.lookup) {
					this.showError(this.rows, __("Attachments could not be loaded."), () => this.loadCandidates());
				}
				return;
			}
			if (lookup !== this.lookup) return;

			this.rows.replaceChildren();
			if (response.items.length) this.renderCandidates(response.items);
			else this.rows.append(node("p", "text-muted", __("No attachments match these filters.")));
			if (this.starts.length > 1 || response.next != null) {
				const pager = node("div", "dinext-attachments-actions dinext-attachments-pager");
				if (this.starts.length > 1) pager.append(button(__("Previous", null, translationContext), () => {
					this.starts.pop();
					this.loadCandidates();
				}));
				if (response.next != null) pager.append(button(__("Next"), () => {
					this.starts.push(response.next);
					this.loadCandidates();
				}));
				this.rows.append(pager);
			}
			this.updateSelection();
		}

		renderCandidates(items) {
			const states = {
				available: [__("Ready to Register"), "gray"],
				registered: [__("Already Registered"), "green"],
				unsupported: [__("Unsupported Format"), "orange"],
				readOnly: [__("Registration Unavailable"), "gray"],
			};
			const { viewport, body } = table([
				__("Select", null, translationContext), __("File"), __("Added On"),
				__("Source Record"), __("Registration Status"), __("Actions"),
			]);
			viewport.classList.add("dinext-attachments-list");
			for (const item of items) {
				const wasSelected = this.selected.get(item.file);
				if (wasSelected && (!item.can_select || wasSelected.selection !== item.selection)) {
					this.selected.delete(item.file);
				}
				const row = body.insertRow();
				const checkbox = node("input");
				checkbox.type = "checkbox";
				checkbox.dataset.file = item.file;
				checkbox.dataset.selectable = String(item.can_select);
				checkbox.setAttribute("aria-label", __("Select {0}", [item.filename]));
				checkbox.addEventListener("change", () => {
					if (checkbox.checked) this.selected.set(item.file, item);
					else this.selected.delete(item.file);
					this.updateSelection();
				});
				row.insertCell().append(checkbox);
				row.insertCell().append(node("span", "dinext-attachments-name", item.filename));
				row.insertCell().textContent = frappe.datetime.str_to_user(item.added_at);
				row.insertCell().append(link(sourceLabel(item),
					frappe.utils.get_form_link(item.source_doctype, item.source_name)));
				const state = item.state === "available" && !item.can_select ? "readOnly" : item.state;
				row.insertCell().append(pill(...states[state]));
				const actions = node("div", "dinext-attachments-actions");
				if (item.selection && item.state !== "unsupported") {
					const query = new URLSearchParams({ file: item.file, selection: item.selection });
					actions.append(link(item.preview_inline ? __("Preview Attachment") : __("Download Attachment"),
						endpoint + "preview?" + query, item.preview_inline));
				}
				if (item.document) actions.append(documentLink(item.document));
				row.insertCell().append(actions);
			}
			this.rows.append(viewport);
		}

		updateSelection(loading = false) {
			const count = this.selected.size;
			const limitReached = count >= this.settings.batch_limit;
			const hasDestination = Boolean(this.settings.companies.length && this.settings.categories.length);
			this.summary.textContent = !hasDestination ? __("No archive destinations are available.")
				: limitReached ? __("{0} selected (batch limit)", [count]) : __("{0} selected", [count]);
			this.clearButton.disabled = !count;
			this.reviewButton.disabled = loading || !count;
			for (const checkbox of this.rows.querySelectorAll("[data-file]")) {
				checkbox.checked = this.selected.has(checkbox.dataset.file);
				checkbox.disabled = !hasDestination || checkbox.dataset.selectable !== "true"
					|| (limitReached && !checkbox.checked);
			}
		}

		confirm() {
			const selected = Array.from(this.selected.values());
			if (!selected.length) return;
			const sourceDoctype = this.sourceDoctype;
			const panel = node("div", "dinext-attachments-confirm");
			const { viewport, body } = table([__("File"), __("Source Record")]);
			for (const item of selected) {
				const row = body.insertRow();
				row.insertCell().textContent = item.filename;
				row.insertCell().textContent = sourceLabel(item);
			}
			const fields = node("div", "dinext-attachments-destinations");
			const company = selectField(fields, "company", __("Archive Company"), __("Select a company"),
				this.settings.companies.map((name) => [name, name]));
			const category = selectField(fields, "category", __("Archive Category"), __("Select a category"),
				this.settings.categories.map((name) => [name, name]));
			const error = node("p", "dinext-attachments-error");
			error.setAttribute("role", "alert");
			panel.append(viewport, fields, error);

			let pending = false;
			let focus = this.reviewButton;
			const dialog = new frappe.ui.Dialog({
				title: __("Review Attachment Registration"),
				size: "large",
				static: true,
				fields: [{ fieldtype: "HTML", fieldname: "selection" }],
				secondary_action_label: __("Cancel"),
				secondary_action: () => dialog.hide(),
				primary_action_label: __("Register Selected Attachments"),
				primary_action: async () => {
					if (pending || !company.value || !category.value) return;
					pending = true;
					error.textContent = "";
					updateActions();
					let response;
					try {
						response = await request("register_selected", {
							source_doctype: sourceDoctype,
							entries: selected.map(({ file, selection }) => ({ file, selection })),
							company: company.value, category: category.value,
						}, "POST");
					} catch {
						error.textContent = __("Registration could not be confirmed. Try again.");
						pending = false;
						updateActions();
						return;
					}
					focus = this.showResults(selected, response.items);
					dialog.hide();
					this.selected.clear();
					this.loadCandidates();
				},
			});
			const updateActions = () => {
				dialog.get_primary_btn()
					.text(pending ? __("Registering…") : __("Register Selected Attachments"))
					.prop("disabled", pending || !company.value || !category.value);
				dialog.get_secondary_btn().prop("disabled", pending);
				company.disabled = category.disabled = pending;
			};
			fields.addEventListener("change", updateActions);
			dialog.fields_dict.selection.$wrapper.get(0).append(panel);
			dialog.$wrapper.one("hidden.bs.modal", () => {
				dialog.$wrapper.remove();
				focus.focus();
			});
			updateActions();
			dialog.show();
		}

		showResults(selected, items) {
			const states = {
				added: [__("Added to Archive"), "green"],
				skipped: [__("Skipped"), "gray"],
				error: [__("Registration Failed"), "red"],
			};
			const title = node("h4", "", __("Registration Results"));
			title.tabIndex = -1;
			const { viewport, body } = table([__("File"), __("Result"), __("Actions")]);
			const byFile = new Map(items.map((item) => [item.file, item]));
			for (const original of selected) {
				const result = byFile.get(original.file);
				const row = body.insertRow();
				row.insertCell().append(node("span", "dinext-attachments-name", original.filename));
				const status = row.insertCell();
				status.append(pill(...states[result?.status || "error"]));
				if (result?.message && result.status !== "added") {
					status.append(node("div", "text-muted", result.message));
				}
				const actions = node("div", "dinext-attachments-actions");
				if (result?.document) actions.append(documentLink(result.document));
				if (result?.revision) actions.append(link(__("Open Revision"),
					"/app/dinext-document-revision/" + encodeURIComponent(result.revision)));
				row.insertCell().append(actions);
			}
			this.results.replaceChildren(title, viewport);
			this.results.hidden = false;
			return title;
		}

		showError(target, message, retry) {
			const label = node("p", "dinext-attachments-error", message);
			label.setAttribute("role", "alert");
			const actions = node("div", "dinext-attachments-actions");
			actions.append(button(__("Retry"), retry));
			target.replaceChildren(label, actions);
		}
	}

	frappe.pages["dinext-attachments"].on_page_load = (wrapper) => {
		wrapper.dinextAttachments = new AttachmentsPage(wrapper);
	};
	frappe.pages["dinext-attachments"].on_page_show = (wrapper) => wrapper.dinextAttachments.show();
})();
