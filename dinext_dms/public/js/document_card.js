(() => {
	const request = (module, name, args = {}, type = "GET") =>
		frappe.call({ method: `dinext_dms.${module}.${name}`, args, type }).then(({ message }) => message);
	const api = (name, args, type) => request("api", name, args, type);
	const consoleRequest = (name, args, type) => request("console", name, args, type);

	function documentUrl(name, revision, page) {
		const params = {};
		if (name) params.document = name;
		if (revision) params.revision = revision;
		if (page) params.page = page;
		return frappe.document_management.helpers.desk_page_url("document-management-console", params);
	}

	function revisionUrl(revision, representation) {
		return "/api/method/dinext_dms.api.read_revision?" +
			new URLSearchParams({ revision, representation });
	}

	function present(revision, document = revision) {
		const context = document.primary_context;
		return {
			name: revision.document,
			sealed: Boolean(revision.sealed_at),
			revision: revision.name,
			action_revision: revision.action_revision,
			action_revisions: revision.action_revisions || [],
			document_name: revision.title,
			document_code: revision.document_number,
			document_date: revision.document_date,
			search_excerpt: revision.snippet,
			category: document.category,
			expiry_date: document.expiry_date,
			review_date: document.review_date,
			company: document.company,
			status: revision.state,
			version: revision.number,
			original_file: revision.filename,
			original_download: revisionUrl(revision.name, "original"),
			document_file: revision.preview_ready ? "preview.pdf" : null,
			document_download: revision.preview_ready ? revisionUrl(revision.name, "preview") : null,
			thumbnail_url: revision.preview_ready ? revisionUrl(revision.name, "thumbnail") : null,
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
				...frappe.dinext_dms.targetPicker.fields({
					typeName: "primary_doctype", typeLabel: __("Primary Context Type"),
					recordName: "primary_name", recordLabel: __("Primary Context"),
				}),
			);
		} else if (reference) {
			fields.push({ fieldtype: "Check", fieldname: "reuse_original", label: __("Reuse the previous original") });
		}
		fields.push({ fieldtype: "HTML", fieldname: "original" });
		const requests = new Map();
		const dialog = showDialog(existing ? __("New Revision") : __("New Document"), fields, __("Save Draft"),
			async (values) => {
				const files = values.reuse_original && reference ? [null] : Array.from(file.files);
				if (!files.length) {
					frappe.msgprint(__("Select an original file."));
					return false;
				}
				let lastSaved;
				const failed = [];
				for (const original of files) {
					let item = requests.get(original);
					if (item?.saved) {
						lastSaved = item.saved;
						continue;
					}
					const metadata = {
						title: files.length === 1 ? values.title : original.name.replace(/\.[^.]+$/, ""),
						document_number: files.length === 1 ? values.document_number || "" : "",
					};
					if (existing) {
						metadata.document = existing.name;
					} else {
						Object.assign(metadata, {
							category: values.category, company: values.company,
							primary_doctype: values.primary_doctype || "", primary_name: values.primary_name || "",
							management_mode: settings.categories.find(({ name }) => name === values.category).mode,
						});
					}
					if (!original) metadata.reuse_revision = reference.name;
					const signature = JSON.stringify(metadata);
					if (!item || item.signature !== signature) {
						item = { signature, id: crypto.randomUUID() };
						requests.set(original, item);
					}
					const payload = new FormData();
					for (const [fieldname, value] of Object.entries(metadata)) payload.set(fieldname, value);
					if (original) payload.set("file", original);
					payload.set("operation_id", item.id);
					try {
						const response = await fetch("/api/method/dinext_dms.api.ingest", {
							method: "POST", headers: { "X-Frappe-CSRF-Token": frappe.csrf_token }, body: payload,
						});
						const result = await response.json();
						if (!response.ok || !result.message?.document) throw new Error();
						lastSaved = item.saved = result.message;
					} catch {
						failed.push(original?.name || reference.title);
					}
				}
				if (failed.length) {
					status.textContent = __("Could not save {0}. Check the files and try again.", [failed.join(", ")]);
					return false;
				}
				if (files.length > 1) {
					frappe.show_alert({ message: __("Uploaded {0} documents", [files.length]), indicator: "green" });
				}
				await afterSave(lastSaved.document, lastSaved.name);
			},
		);
		const label = document.createElement("label");
		label.className = "control-label";
		label.textContent = existing ? __("Original File") : __("Original files");
		const file = document.createElement("input");
		file.type = "file";
		file.multiple = !existing;
		file.className = "form-control input-with-feedback";
		file.accept = ".pdf,.docx,.xlsx,.pptx,.jpg,.jpeg,.png,.tif,.tiff,.txt";
		const status = document.createElement("p");
		status.setAttribute("role", "status");
		file.addEventListener("change", () => {
			const batch = file.files.length > 1;
			dialog.set_df_property("title", "reqd", !batch);
			for (const name of ["title", "document_number"]) dialog.set_df_property(name, "hidden", batch);
			if (!batch && file.files[0] && !dialog.get_value("title")) {
				dialog.set_value("title", file.files[0].name.replace(/\.[^.]+$/, ""));
			}
			status.textContent = batch ? __("Each file will become a separate draft named after the file.") : "";
		});
		label.append(file);
		dialog.fields_dict.original.$wrapper.get(0).append(label, status);
		dialog.show();
	}

	function quickEdit(detail, revision, afterSave) {
		const editable = detail.can_revise && detail.effective?.name === revision.name;
		const dateFields = [
			{ fieldname: "expiry_date", label: __("Expiry Date") },
			{ fieldname: "review_date", label: __("Review Date") },
		];
		const fields = [
			{ fieldtype: "Data", fieldname: "title", label: __("Title"), default: revision.title,
				reqd: editable, read_only: !editable },
			{ fieldtype: "Data", fieldname: "document_number", label: __("Document Number"),
				default: revision.document_number, read_only: !editable },
			...dateFields.map((field) => ({ ...field, fieldtype: "Date", default: detail[field.fieldname] })),
		];
		let help = __("Changing the title or number creates a working revision from this original.");
		if (!editable) {
			help = detail.working ? __("Finish the working revision or discard its draft before changing the title or number.")
				: __("Select the effective revision to change its title or number.");
		}
		fields.push({ fieldtype: "HTML", fieldname: "revision_help" });
		let operationId, previousValues;
		const dialog = showDialog(__("Quick Edit"), fields, __("Save"), async (values) => {
			const changes = {};
			for (const { fieldname } of dateFields) {
				const value = values[fieldname] || "";
				if (value !== (detail[fieldname] || "")) changes[fieldname] = value;
			}
			for (const field of ["title", "document_number"]) {
				const value = values[field] || "";
				if (editable && value !== (revision[field] || "")) changes[field] = value;
			}
			if (!Object.keys(changes).length) return;
			const signature = JSON.stringify(changes);
			if (signature !== previousValues) {
				previousValues = signature;
				operationId = crypto.randomUUID();
			}
			const result = await consoleRequest("quick_edit", {
				document: detail.name, revision: revision.name, operation_id: operationId, ...changes,
			}, "POST");
			await afterSave(result.document, result.revision);
		});
		dialog.fields_dict.revision_help.$wrapper.text(help);
		if (!editable) {
			const target = detail.working || detail.effective;
			if (target) {
				dialog.set_secondary_action_label(detail.working ? __("Open working revision") : __("Open effective revision"));
				dialog.set_secondary_action(() => { dialog.hide(); return afterSave(detail.name, target.name); });
			}
		}
		dialog.show();
	}

	function addReference(document, afterSave) {
		const fields = [
			...frappe.dinext_dms.targetPicker.fields({
				typeName: "target_doctype", typeLabel: __("Reference Type"),
				recordName: "target_name", recordLabel: __("Reference"), required: true,
			}),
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
				placeholder: __("Select Tags"), input_class: "w-100 dms-tag-picker",
				default: [...assigned],
				get_data: (text = "") => choices.filter(({ name }) => name.toLowerCase().includes(text.toLowerCase()))
					.map(({ name }) => ({ label: name, value: name, description: "" })),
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
		const { withWorkflowComment, runWorkflowOperation, workflowRequest, reportWorkflowError } = frappe.dinext;
		let lastComment, requestId;
		return withWorkflowComment(action, async (comment) => {
			if (!requestId || comment !== lastComment) {
				lastComment = comment;
				requestId = crypto.randomUUID();
			}
			try {
				await runWorkflowOperation(null, async () => {
					await workflowRequest("dinext_common.workflow_approval.api.vote", {
						task_name: action.task_name, transition_uuid: action.transition_uuid,
						comment, request_id: requestId,
					});
					await afterSave(detail.name, revision.name);
				});
			} catch (error) {
				reportWorkflowError(error);
			}
		});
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
		if (revision.can_register) add("register", __("Register"), "fa-archive", mutate("register_archive_revision"));
		if (revision.can_submit) add("review", __("Request Review"), "fa-paper-plane-o", mutate("request_review"));
		if (detail.can_revise) add("new-revision", __("New Revision"), "fa-files-o", () => upload(settings, detail, afterSave));
		if (detail.can_edit_tags) add("quick-edit", __("Quick Edit"), "fa-pencil", () => quickEdit(detail, revision, afterSave));
		if (detail.can_edit_tags) add("edit-tags", __("Edit Tags"), "fa-tags", () => editTags(settings, detail, afterSave));
		if (detail.can_edit_tags && [revision.preview_status, revision.ocr_status].includes("Failed")) {
			add("retry-processing", __("Retry Processing"), "fa-refresh", mutate("retry_processing"));
		}
		if (revision.can_discard) {
			add("discard", __("Discard Draft"), "fa-trash", () => frappe.confirm(__("Discard this working revision?"), () => {
				api("discard_draft", { revision: revision.name }, "POST")
					.then(() => afterSave(detail.name)).catch(showError);
			}));
		}
		return result;
	}


	const shareMethods = {
		create: "dinext_dms.sharing.create_share_link",
		list: "dinext_dms.sharing.get_share_links",
		revoke: "dinext_dms.sharing.revoke_share_link",
	};

	function revisionLabel(item, detail) {
		let label = __("Revision {0}", [item.number]) + " · " + __(item.state);
		if (item.acknowledgment_state) label += " · " + __(item.acknowledgment_state);
		if (item.name === detail.effective?.name) label += " · " + __("Effective Revision");
		if (item.name === detail.working?.name) label += " · " + __("Working Revision");
		return label;
	}

	function copyLink(document, revision, page) {
		const link = window.location.origin + documentUrl(document, revision, page);
		return navigator.clipboard.writeText(link).then(() => {
			frappe.show_alert({ message: __("Link copied to clipboard!"), indicator: "green" });
		}).catch(() => frappe.msgprint(__("Could not copy link.")));
	}

	function documentActions(settings, detail, item, afterSave, tools, page) {
		if (!detail || !item) return [];
		const available = actions(settings, detail, item, afterSave);
		const add = (key, label, icon, run) => available.push({ key, label, icon, run });
		add("chat", __("Chat with Documents"), "fa-comment-o", () => tools.openChat(detail.name, item.name));
		if (item.sealed_at) {
			add("archive-export", __("Export ZIP"), "fa-file-archive-o",
				() => tools.exportZip([{ document: detail.name, revision: item.name }]));
		}
		if (detail.can_share && detail.effective?.name === item.name) {
			add("external-links", __("External share links"), "fa-external-link",
				() => tools.manageShares({ name: detail.name, revision: item.name }));
		}
		if (detail.can_edit_tags) {
			add("trash", __("Move to Trash"), "fa-trash-o", () => tools.moveToTrash(detail.name));
			add("reference", __("Add Reference"), "fa-link", () => addReference(detail, afterSave));
		}
		add("copy-link", __("Copy Link"), "fa-clipboard", () => copyLink(detail.name, item.name, page));
		available.push({ key: "download", label: __("Download Original File"), icon: "fa-download",
			href: revisionUrl(item.name, "original") });
		return available;
	}

	function workflowActions(detail, item, afterSave) {
		return (item?.approval_actions || []).map((action) => ({
			key: `vote-${action.transition_uuid}`,
			label: action.label,
			html: frappe.dinext.workflowTransitionLabel(action, action.label),
			run: () => vote(action, detail, item, afterSave),
		}));
	}

	const actionTemplate = `
		<div v-if="workflowActions.length" class="dms-sidebar-workflow">
			<div v-if="workflowActions.length > 2" class="dropup actions-btn-group">
				<button type="button" class="btn btn-default dropdown-toggle"
					data-toggle="dropdown" aria-haspopup="true" aria-expanded="false" :disabled="busy">
					{{ __("Workflow") }}
				</button>
				<div class="dropdown-menu">
					<button v-for="action in workflowActions" :key="action.key" :data-action="action.key"
						type="button" class="dropdown-item" :aria-label="action.label"
						:disabled="busy" @click="runAction(action.run)" v-html="action.html"></button>
				</div>
			</div>
			<template v-else>
				<button v-for="action in workflowActions" :key="action.key" :data-action="action.key"
					type="button" class="btn btn-default" :aria-label="action.label"
					:disabled="busy" @click="runAction(action.run)" v-html="action.html"></button>
			</template>
		</div>
		<div class="dms-sidebar-utilities">
			<template v-for="action in availableActions" :key="action.key">
				<a v-if="action.href" :href="action.href" target="_blank" rel="noopener"
					class="btn btn-download dms-icon-btn" :data-action="action.key"
					:title="action.label" :aria-label="action.label"><i class="fa" :class="action.icon" aria-hidden="true"></i></a>
				<button v-else type="button" class="btn dms-icon-btn"
					:class="action.key === 'copy-link' ? 'btn-copy-link' : 'btn-default'"
					:data-action="action.key" :title="action.label" :aria-label="action.label"
					:disabled="busy" @click="runAction(action.run)"><i class="fa" :class="action.icon" aria-hidden="true"></i></button>
			</template>
		</div>
	`;

	async function createFromDesk() {
		await frappe.require("/assets/dinext_dms/js/target_picker.js");
		const settings = await consoleRequest("options");
		if (settings.can_create) upload(settings, null, (name) => frappe.set_route("Form", "Document", name));
	}

	frappe.provide("frappe.dinext_dms");
	frappe.dinext_dms.documentCard = {
		request, api, consoleRequest, documentUrl, present, showDialog, showError, upload,
		shareMethods, revisionLabel, documentActions, workflowActions, createFromDesk, actionTemplate,
	};
})();
