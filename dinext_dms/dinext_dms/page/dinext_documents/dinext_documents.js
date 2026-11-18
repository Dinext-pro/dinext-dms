(() => {
	const api = "dinext_dms.api.";
	const method = (name, args = {}, type = "GET") =>
		frappe.call({ method: api + name, args, type }).then(({ message }) => message);

	function node(tag, className, caption) {
		const result = document.createElement(tag);
		if (className) result.className = className;
		if (caption) result.textContent = caption;
		return result;
	}

	function button(caption, action, primary = false) {
		const result = node("button", "btn btn-sm " + (primary ? "btn-primary" : "btn-default"), caption);
		result.type = "button";
		result.addEventListener("click", action);
		return result;
	}

	function link(caption, url, external = false) {
		const result = node("a", "btn btn-default btn-sm", caption);
		result.href = url;
		if (external) {
			result.target = "_blank";
			result.rel = "noopener noreferrer";
		}
		return result;
	}

	function originalUrl(revision, representation = "original") {
		return "/api/method/" + api + "read_revision?" + new URLSearchParams({
			revision: revision.name, representation,
		});
	}

	function routeTo(name) {
		frappe.set_route("dinext-documents", name);
	}

	class DocumentsPage {
		constructor(wrapper) {
			this.wrapper = wrapper;
			this.page = frappe.ui.make_app_page({
				parent: wrapper,
				title: __("Documents"),
				single_column: true,
			});
			this.root = node("section", "dinext-dms");
			this.page.main.get(0).append(this.root);
			this.query = "";
			this.scope = "effective";
			this.start = 0;
			this.page.add_inner_button(__("My Approvals"), () => frappe.set_route("my-approvals"));
			frappe.require("/assets/dinext_dms/css/documents.css");
		}

		async render() {
			const renderId = this.renderId = (this.renderId || 0) + 1;
			const documentName = frappe.get_route()[1];
			this.root.replaceChildren(node("p", "text-muted", __("Loading…")));
			this.page.clear_secondary_action();
			try {
				this.configuration ||= await method("options");
				const data = documentName
					? await method("get_document", { document: documentName })
					: await method("list_documents", { scope: this.scope, query: this.query, start: this.start });
				if (renderId !== this.renderId) return;
				this.root.replaceChildren();
				this.page.clear_primary_action();
				if (documentName) {
					this.document(data);
				} else {
					this.list(data);
				}
			} catch (error) {
				if (renderId === this.renderId) {
					this.root.replaceChildren(node("p", "text-muted", __("The documents could not be opened.")));
				}
			}
		}

		list(data) {
			this.page.set_title(__("Documents"));
			if (this.configuration.can_create) {
				this.page.set_primary_action(__("New Document"), () => this.upload());
			}
			if (this.configuration.can_import_attachments) {
				this.page.set_secondary_action(__("Add from Dinext Attachments"),
					() => frappe.set_route("dinext-attachments"));
			}
			const controls = node("form", "dinext-dms-actions");
			const search = node("input", "form-control input-with-feedback dinext-dms-query");
			search.placeholder = __("Search documents");
			search.setAttribute("aria-label", __("Search documents"));
			search.value = this.query;
			const scope = node("select", "form-control input-with-feedback dinext-dms-scope");
			scope.setAttribute("aria-label", __("Document view"));
			for (const [value, label] of [
				["effective", __("Effective Documents")], ["archive", __("Archive")],
				["working", __("Working Revisions")], ["processing_errors", __("Processing Errors")],
			]) {
				scope.append(new Option(label, value));
			}
			scope.value = this.scope;
			const apply = (event) => {
				event.preventDefault();
				this.scope = scope.value;
				this.query = search.value;
				this.start = 0;
				this.render();
			};
			const submit = node("button", "btn btn-primary btn-sm", __("Search"));
			controls.append(scope, search, submit);
			controls.addEventListener("submit", apply);
			scope.addEventListener("change", apply);
			this.root.append(controls);
			if (!data.items.length) {
				this.root.append(node("p", "text-muted", __("No documents found.")));
			}
			for (const row of data.items) {
				const header = node("div", "dinext-dms-list-row");
				const name = button(row.title, () => routeTo(row.document));
				name.classList.add("dinext-dms-title");
				header.append(name, node("span", "text-muted", [row.category, row.company, __(row.state)].join(" · ")));
				this.root.append(header);
			}
			if (this.start || data.next !== null) {
				const actions = node("div", "dinext-dms-actions");
				if (this.start) actions.append(button(__("Previous"), () => {
					this.start = Math.max(0, this.start - 25);
					this.render();
				}));
				if (data.next !== null) actions.append(button(__("Next"), () => {
					this.start = data.next;
					this.render();
				}));
				this.root.append(actions);
			}
		}

		document(data) {
			const title = (data.effective || data.working || data.history[0]).title;
			this.page.set_title(title);
			this.root.append(button(__("All Documents"), () => frappe.set_route("dinext-documents")));
			this.root.append(node("p", "text-muted dinext-dms-document-meta",
				[__(data.mode), data.category, data.company].join(" · ")));
			const revisions = node("div", "dinext-dms-revisions");
			if (data.effective) revisions.append(this.revisionCard(__("Effective Revision"), data.effective));
			if (data.working) revisions.append(this.revisionCard(__("Working Revision"), data.working));
			this.root.append(revisions);
			if (data.primary_context) {
				const { doctype, name } = data.primary_context;
				const context = node("section", "dinext-dms-card");
				context.append(node("h4", "", __("Primary Context")),
					link(__(doctype) + " " + name, frappe.utils.get_form_link(doctype, name)));
				this.root.append(context);
			}
			if (data.can_revise) this.page.set_primary_action(__("New Revision"), () => this.upload(data));
			this.root.append(button(__("Add Reference"), () => this.addReference(data)));

			const history = node("section", "dinext-dms-card");
			history.append(node("h4", "", __("Revision History")));
			for (const revision of data.history) {
				const line = node("div", "dinext-dms-list-row");
				line.append(node("span", "", __("Revision {0}", [revision.number]) + " · " + __(revision.state)),
					link(__("Open Revision"), "/app/dinext-document-revision/" + encodeURIComponent(revision.name)));
				history.append(line);
			}
			this.root.append(history);

			if (data.references.length) {
				const section = node("section", "dinext-dms-card");
				section.append(node("h4", "", __("Related Records")));
				for (const reference of data.references) {
					section.append(link(__(reference.doctype) + " " + reference.name,
						frappe.utils.get_form_link(reference.doctype, reference.name)));
				}
				this.root.append(section);
			}
		}

		addReference(data) {
			const fields = [
				{ fieldtype: "Select", fieldname: "target_doctype", label: __("Reference Type"),
					options: ["", ...this.configuration.target_types], reqd: 1 },
				{ fieldtype: "Dynamic Link", fieldname: "target_name", label: __("Reference"),
					options: "target_doctype", reqd: 1 },
				{ fieldtype: "Select", fieldname: "revision", label: __("Pinned Revision"),
					options: ["", ...data.history.map(({ name, number }) => ({
						value: name, label: __("Revision {0}", [number]),
					}))] },
				{ fieldtype: "Check", fieldname: "evidence", label: __("Evidence") },
			];
			const dialog = new frappe.ui.Dialog({
				title: __("Add Reference"),
				fields,
				primary_action_label: __("Add Reference"),
				primary_action: async ({ target_doctype, target_name, revision, evidence }) => {
					dialog.disable_primary_action();
					try {
						await method("link", {
							document: data.name, target_doctype, target_name, revision,
							relation: evidence ? "Evidence" : "Related",
						}, "POST");
						dialog.hide();
						this.render();
					} finally {
						dialog.enable_primary_action();
					}
				},
			});
			dialog.show();
		}

		revisionCard(label, revision) {
			const card = node("article", "dinext-dms-card");
			card.dataset.revision = revision.name;
			card.append(node("h4", "", label),
				node("p", "", __("Revision {0}", [revision.number]) + " · " + __(revision.state)));
			const row = node("div", "dinext-dms-actions");
			row.append(link(__("Download Original"), originalUrl(revision)),
				link(__("Preview PDF"), originalUrl(revision, "preview"), true),
				link(__("Open Revision"), "/app/dinext-document-revision/" + encodeURIComponent(revision.name)));
			const action = (label_, name) => button(label_, async (event) => {
				const clicked = event.currentTarget;
				clicked.disabled = true;
				clicked.dataset.operationId ||= crypto.randomUUID();
				try {
					await method(name, { revision: revision.name, operation_id: clicked.dataset.operationId }, "POST");
					this.render();
				} finally {
					clicked.disabled = false;
				}
			}, true);
			if (revision.can_register) row.append(action(__("Register"), "register_archive_revision"));
			if (revision.can_submit) row.append(action(__("Request Review"), "request_review"));
			if (revision.can_discard) row.append(button(__("Discard Draft"), () => {
				frappe.confirm(__("Discard this working revision?"), async () => {
					await method("discard_draft", { revision: revision.name }, "POST");
					this.render();
				});
			}));
			card.append(row);
			return card;
		}

		upload(existing) {
			const settings = this.configuration;
			const reference = existing && (existing.effective || existing.history[0]);
			const fields = [
				{ fieldtype: "Data", fieldname: "title", label: __("Title"), reqd: 1, default: reference?.title },
				{ fieldtype: "Data", fieldname: "document_number", label: __("Document Number"),
					default: reference?.document_number },
			];
			if (!existing) {
				fields.push(
					{ fieldtype: "Select", fieldname: "category", label: __("Category"),
						options: ["", ...settings.categories.map((item) => item.name)], reqd: 1 },
					{ fieldtype: "Select", fieldname: "company", label: __("Company"),
						options: ["", ...settings.companies], reqd: 1 },
					{ fieldtype: "Select", fieldname: "primary_doctype", label: __("Primary Context Type"),
						options: ["", ...settings.target_types] },
					{ fieldtype: "Dynamic Link", fieldname: "primary_name", label: __("Primary Context"),
						options: "primary_doctype", depends_on: "eval:doc.primary_doctype" },
				);
			} else if (reference) {
				fields.push({ fieldtype: "Check", fieldname: "reuse_original", label: __("Reuse the previous original") });
			}
			fields.push({ fieldtype: "HTML", fieldname: "original" });
			let requestId = crypto.randomUUID();
			const dialog = new frappe.ui.Dialog({
				title: existing ? __("New Revision") : __("New Document"),
				fields,
				primary_action_label: __("Save Draft"),
				primary_action: async (values) => {
					const payload = new FormData();
					for (const name of ["title", "document_number", "category", "company", "primary_doctype", "primary_name"]) {
						if (values[name]) payload.set(name, values[name]);
					}
					if (existing) {
						payload.set("document", existing.name);
					} else {
						payload.set("management_mode", settings.categories.find((item) => item.name === values.category).mode);
					}
					if (values.reuse_original && reference) {
						payload.set("reuse_revision", reference.name);
					} else if (file.files.length) {
						payload.set("file", file.files[0]);
					} else {
						frappe.msgprint(__("Select an original file."));
						return;
					}
					payload.set("operation_id", requestId);
					dialog.disable_primary_action();
					try {
						const response = await fetch("/api/method/" + api + "ingest", {
							method: "POST", headers: { "X-Frappe-CSRF-Token": frappe.csrf_token }, body: payload,
						});
						const result = await response.json();
						if (!response.ok || !result.message?.document) {
							frappe.msgprint(__("The original could not be saved. Check the file and your access."));
							return;
						}
						dialog.hide();
						if (existing) this.render();
						else routeTo(result.message.document);
					} finally {
						dialog.enable_primary_action();
					}
				},
			});
			const fileBlock = dialog.fields_dict.original.$wrapper.get(0);
			const label = node("label", "control-label", __("Original File"));
			const file = node("input", "form-control input-with-feedback");
			file.type = "file";
			file.accept = ".pdf,.docx,.xlsx,.pptx,.jpg,.jpeg,.png,.tif,.tiff,.txt";
			label.append(file);
			fileBlock.append(label);
			dialog.$wrapper.on("change", () => { requestId = crypto.randomUUID(); });
			dialog.show();
		}
	}

	frappe.pages["dinext-documents"].on_page_load = (wrapper) => {
		wrapper.dinextDocuments = new DocumentsPage(wrapper);
	};
	frappe.pages["dinext-documents"].on_page_show = (wrapper) => wrapper.dinextDocuments.render();
})();
