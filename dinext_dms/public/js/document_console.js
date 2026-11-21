(() => {
	const request = (module, name, args = {}, type = "GET") =>
		frappe.call({ method: `dinext_dms.${module}.${name}`, args, type }).then(({ message }) => message);
	const api = (name, args, type) => request("api", name, args, type);
	const consoleRequest = (name, args, type) => request("console", name, args, type);

	function documentUrl(name) {
		const url = "/app/document-management-console";
		return name ? url + "?" + new URLSearchParams({ document: name }) : url;
	}

	function revisionUrl(revision, representation) {
		return "/api/method/dinext_dms.api.read_revision?" +
			new URLSearchParams({ revision, representation });
	}

	function present(revision, document = revision) {
		const context = document.primary_context;
		return {
			name: revision.document,
			revision: revision.name,
			action_revision: revision.action_revision,
			document_name: revision.title,
			document_code: revision.document_number,
			document_date: revision.document_date,
			category: document.category,
			company: document.company,
			status: revision.state,
			version: revision.number,
			original_file: revision.filename,
			original_download: revisionUrl(revision.name, "original"),
			document_file: revision.preview_ready ? "preview.pdf" : null,
			document_download: revision.preview_ready ? revisionUrl(revision.name, "preview") : null,
			ocr_status: revision.ocr_status,
			party_type: context?.doctype,
			party_name: context?.name,
			tags: document.tags,
		};
	}

	function showError() {
		frappe.msgprint(__("The document could not be updated. Check your access and try again."));
	}

	function showDialog(title, fields, label, submit) {
		const dialog = new frappe.ui.Dialog({
			title,
			fields,
			primary_action_label: label,
			primary_action: async (values) => {
				dialog.disable_primary_action();
				try {
					if (await submit(values, dialog) !== false) dialog.hide();
				} catch (error) {
					showError();
				} finally {
					dialog.enable_primary_action();
				}
			},
		});
		return dialog;
	}

	function upload(settings, existing, afterSave) {
		const reference = existing && (existing.effective || existing.history[0]);
		const fields = [
			{ fieldtype: "Data", fieldname: "title", label: __("Title"), reqd: 1, default: reference?.title },
			{ fieldtype: "Data", fieldname: "document_number", label: __("Document Number"),
				default: reference?.document_number },
		];
		if (!existing) {
			fields.push(
				{ fieldtype: "Select", fieldname: "category", label: __("Category"),
					options: ["", ...settings.categories.map(({ name }) => name)], reqd: 1 },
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
		const dialog = showDialog(existing ? __("New Revision") : __("New Document"), fields, __("Save Draft"),
			async (values) => {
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
					return false;
				}
				payload.set("operation_id", requestId);
				const response = await fetch("/api/method/dinext_dms.api.ingest", {
					method: "POST", headers: { "X-Frappe-CSRF-Token": frappe.csrf_token }, body: payload,
				});
				const result = await response.json();
				if (!response.ok || !result.message?.document) {
					frappe.msgprint(__("The original could not be saved. Check the file and your access."));
					return false;
				}
				await afterSave(result.message.document, result.message.name);
			},
		);
		const label = document.createElement("label");
		label.className = "control-label";
		label.textContent = __("Original File");
		const file = document.createElement("input");
		file.type = "file";
		file.className = "form-control input-with-feedback";
		file.accept = ".pdf,.docx,.xlsx,.pptx,.jpg,.jpeg,.png,.tif,.tiff,.txt";
		label.append(file);
		dialog.fields_dict.original.$wrapper.get(0).append(label);
		dialog.$wrapper.on("change", () => { requestId = crypto.randomUUID(); });
		dialog.show();
	}

	function addReference(settings, document, afterSave) {
		const fields = [
			{ fieldtype: "Select", fieldname: "target_doctype", label: __("Reference Type"),
				options: ["", ...settings.target_types], reqd: 1 },
			{ fieldtype: "Dynamic Link", fieldname: "target_name", label: __("Reference"),
				options: "target_doctype", reqd: 1 },
			{ fieldtype: "Select", fieldname: "revision", label: __("Pinned Revision"),
				options: ["", ...document.history.map(({ name, number }) => ({
					value: name, label: __("Revision {0}", [number]),
				}))] },
			{ fieldtype: "Check", fieldname: "evidence", label: __("Evidence") },
		];
		showDialog(__("Add Reference"), fields, __("Add Reference"), async (values) => {
			await api("link", {
				document: document.name,
				target_doctype: values.target_doctype,
				target_name: values.target_name,
				revision: values.revision,
				relation: values.evidence ? "Evidence" : "Related",
			}, "POST");
			await afterSave(document.name);
		}).show();
	}

	function editTags(settings, document, afterSave) {
		const assigned = new Set(document.tags.map(({ name }) => name));
		const choices = settings.tags.filter((tag) => tag.is_active || assigned.has(tag.name));
		const dialog = showDialog(__("Edit Tags"), [
			{ fieldtype: "MultiSelectList", fieldname: "tags", label: __("Tags"),
				default: [...assigned],
				get_data: (text = "") => choices.filter(({ name }) => name.toLowerCase().includes(text.toLowerCase()))
					.map(({ name }) => ({ label: name, value: name })),
			},
		], __("Save"), async (values) => {
			const selected = new Set(values.tags || []);
			await consoleRequest("update_tags", {
				document: document.name,
				add: JSON.stringify([...selected].filter((tag) => !assigned.has(tag))),
				remove: JSON.stringify([...assigned].filter((tag) => !selected.has(tag))),
			}, "POST");
			await afterSave(document.name);
		});
		dialog.show();
	}

	function vote(action, detail, revision, afterSave) {
		let lastComment, requestId;
		showDialog(action.label, [
			{ fieldtype: "Small Text", fieldname: "comment", label: __("Comment"), reqd: action.comment_is_required },
		], action.label, async ({ comment }) => {
			const text = (comment || "").trim();
			if (!requestId || text !== lastComment) {
				lastComment = text;
				requestId = crypto.randomUUID();
			}
			await frappe.call({
				method: "dinext_common.workflow_approval.api.vote",
				type: "POST",
				args: {
					task_name: action.task_name, transition_uuid: action.transition_uuid,
					comment: text, request_id: requestId,
				},
			});
			frappe.show_alert({ message: __("Decision submitted."), indicator: "green" });
			await afterSave(detail.name, revision.name);
		}).show();
	}

	const operationIds = new Map();
	function actions(settings, detail, revision, afterSave) {
		const result = [];
		const add = (key, label, icon, run) => result.push({ key, label, icon, run });
		const mutate = (name) => async () => {
			const key = `${revision.name}:${name}`;
			if (!operationIds.has(key)) operationIds.set(key, crypto.randomUUID());
			await api(name, { revision: revision.name, operation_id: operationIds.get(key) }, "POST");
			operationIds.delete(key);
			await afterSave(detail.name, revision.name);
		};
		for (const action of revision.approval_actions || []) {
			const icon = { approve: "fa-check", reject: "fa-times" }[action.decision] || "fa-check-square-o";
			add(`vote-${action.transition_uuid}`, action.label, icon, () => vote(action, detail, revision, afterSave));
		}
		if (revision.can_register) add("register", __("Register"), "fa-archive", mutate("register_archive_revision"));
		if (revision.can_submit) add("review", __("Request Review"), "fa-paper-plane-o", mutate("request_review"));
		if (detail.can_revise) add("new-revision", __("New Revision"), "fa-files-o", () => upload(settings, detail, afterSave));
		if (detail.can_edit_tags) add("edit-tags", __("Edit Tags"), "fa-tags", () => editTags(settings, detail, afterSave));
		if (detail.can_edit_tags && [revision.preview_status, revision.ocr_status].includes("Failed")) {
			add("retry-processing", __("Retry Processing"), "fa-refresh", mutate("retry_processing"));
		}
		add("reference", __("Add Reference"), "fa-link", () => addReference(settings, detail, afterSave));
		if (revision.can_discard) {
			add("discard", __("Discard Draft"), "fa-trash", () => frappe.confirm(__("Discard this working revision?"), () => {
				api("discard_draft", { revision: revision.name }, "POST")
					.then(() => afterSave(detail.name)).catch(showError);
			}));
		}
		return result;
	}

	frappe.provide("frappe.document_management");
	frappe.document_management.console_adapter = {
		options: () => consoleRequest("options"),
		async list(filters, start) {
			const result = await consoleRequest("list_documents", { filters: JSON.stringify(filters), start });
			return { ...result, items: result.items.map((row) => present(row)) };
		},
		async detail(document) {
			const url = "/api/method/dinext_dms.console.get_document?" + new URLSearchParams({ document });
			const response = await fetch(url, { cache: "no-store" });
			if (!response.ok) throw new Error("Document unavailable");
			return (await response.json()).message;
		},
		views: () => consoleRequest("list_saved_views"),
		saveView: (view_name, filters) =>
			consoleRequest("save_saved_view", { view_name, filters: JSON.stringify(filters) }, "POST"),
		deleteView: (view) => consoleRequest("delete_saved_view", { view }, "POST"),
		documentUrl,
		present,
		actions,
		newDocument: (settings, afterSave) => upload(settings, null, afterSave),
	};
})();
