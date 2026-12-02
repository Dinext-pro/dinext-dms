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
			document_code: revision.document_number === revision.document ? null : revision.document_number,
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
			tags: document.tags || [],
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

	function uploadRequest(original) {
		let signature, operationId;
		return async (metadata, fieldValues = {}) => {
			const fields = { ...metadata };
			if (Object.keys(fieldValues).length) fields.field_values = JSON.stringify(fieldValues);
			const current = JSON.stringify(fields);
			if (current !== signature) {
				signature = current;
				operationId = crypto.randomUUID();
			}
			const payload = new FormData();
			for (const [fieldname, value] of Object.entries(fields)) payload.set(fieldname, value);
			payload.set("file", original);
			payload.set("operation_id", operationId);
			const response = await fetch("/api/method/dinext_dms.api.ingest", {
				method: "POST", headers: { "X-Frappe-CSRF-Token": frappe.csrf_token }, body: payload,
			});
			const result = await response.json().catch(() => null);
			if (!response.ok || !result?.message?.document) {
				throw Object.assign(new Error("Upload failed"), { status: response.status, type: result?.exc_type });
			}
			return result.message;
		};
	}

	function upload(settings, afterSave, context) {
		let selectedFiles = [];
		const requests = new Map();
		const fields = [
			{ fieldtype: "Data", fieldname: "title", label: __("Title"), reqd: 1 },
			{ fieldtype: "Select", fieldname: "category", label: __("Category"),
				options: ["", ...settings.categories.map(({ name }) => name)], reqd: 1 },
			{ fieldtype: "Select", fieldname: "company", label: __("Company"),
				options: context?.company ? [context.company] : ["", ...settings.companies],
				default: context?.company, read_only: Boolean(context?.company), reqd: 1 },
			...(context ? [] : frappe.dinext_dms.targetPicker.fields({
				typeName: "primary_doctype", typeLabel: __("Primary Context Type"),
				recordName: "primary_name", recordLabel: __("Primary Context"),
			})),
			{ fieldtype: "Button", fieldname: "choose_original", label: __("Upload"), click: selectOriginal },
			{ fieldtype: "HTML", fieldname: "original" },
		];
		async function selectOriginal() {
			const buttons = dialog.get_primary_btn().add(dialog.fields_dict.choose_original.$input);
			buttons.prop("disabled", true);
			try {
				const files = await frappe.dinext_dms.pickFiles({ multiple: true, restrictions: settings.upload_limits.managed });
				if (!files.length) return;
				selectedFiles = files;
				const batch = files.length > 1;
				dialog.set_df_property("title", "reqd", !batch);
				dialog.set_df_property("title", "hidden", batch);
				if (!batch && !dialog.get_value("title")) {
					dialog.set_value("title", files[0].name.replace(/\.[^.]+$/, ""));
				}
				status.textContent = batch ? __("Each file will become a separate draft named after the file.") : files[0].name;
			} catch {
				showError();
			} finally {
				buttons.prop("disabled", false);
			}
		}

		async function saveFiles(values, fieldValues = {}) {
			const failed = [];
			let saved;
			for (const file of selectedFiles) {
				if (!requests.has(file)) requests.set(file, { send: uploadRequest(file) });
				const request = requests.get(file);
				try {
					request.saved ||= await request.send({
						title: selectedFiles.length === 1 ? values.title : file.name.replace(/\.[^.]+$/, ""),
						category: values.category, company: values.company,
						primary_doctype: context?.doctype || values.primary_doctype || "",
						primary_name: context?.name || values.primary_name || "",
					}, fieldValues);
					saved = request.saved;
				} catch {
					failed.push(file.name);
				}
			}
			if (failed.length) {
				status.textContent = __("Could not save {0}. Check the files and try again.", [failed.join(", ")]);
				return false;
			}
			if (selectedFiles.length > 1) {
				frappe.show_alert({ message: __("Uploaded {0} documents", [selectedFiles.length]), indicator: "green" });
			}
			await afterSave(saved.document, saved.name);
		}

		const dialog = showDialog(__("New Document"), fields, __("Save Draft"), async values => {
			if (!selectedFiles.length) {
				frappe.msgprint(__("Select an original file."));
				return false;
			}
			const payload = await consoleRequest("get_creation_fields", { category: values.category, company: values.company });
			if (!payload.required.some(key => payload.values[key] == null || payload.values[key] === ""
				|| Array.isArray(payload.values[key]) && !payload.values[key].length)) return saveFiles(values);
			await frappe.dinext_dms.documentLayout.edit(payload, null, async fields => {
				if (await saveFiles(values, fields) === false) throw new Error("Upload failed");
				dialog.hide();
			}, true);
		});
		const status = dialog.fields_dict.original.$wrapper.attr("role", "status").get(0);
		dialog.show();
	}

	async function uploadRevision(settings, detail, afterSave) {
		const [file] = await frappe.dinext_dms.pickFiles({ restrictions: settings.upload_limits.managed });
		if (!file) return;
		const reference = detail.effective || detail.history[0];
		const document = detail.name;
		const metadata = { document, title: reference.title, document_number: reference.document_number || "" };
		const send = uploadRequest(file);
		const save = async (values) => {
			let revision;
			try {
				revision = await send(metadata, values);
			} catch (error) {
				if (error.type !== "ValidationError") throw error;
				// Another editor may have saved a draft while the picker was open.
				const current = await consoleRequest("get_document", { document }).catch(() => null);
				if (!current?.working) throw error;
				revision = current.working;
			}
			await afterSave(document, revision.name);
		};
		async function attempt() {
			try {
				await save();
			} catch (error) {
				if (error.type === "MandatoryError") {
					const payload = await consoleRequest("get_creation_fields", { document });
					await frappe.dinext_dms.documentLayout.edit(payload, null, save, true);
				} else if (!error.status || error.status >= 500) {
					frappe.confirm(__("Could not save the revision. Retry the upload?"), () => void attempt().catch(showError));
				} else {
					showError();
				}
			}
		}
		await attempt();
	}

	function relatedRecords(document) {
		const context = document?.primary_context;
		return [
			...(context ? [{ ...context, relation: "Primary Context" }] : []),
			...(document?.references || []),
		];
	}

	function referenceDialog(document, save, unlink) {
		const records = relatedRecords(document);
		const fields = [
			{ fieldtype: "HTML", fieldname: "related_records" },
			...frappe.dinext_dms.targetPicker.fields({
				typeName: "target_doctype", typeLabel: __("Reference Type"),
				recordName: "target_name", recordLabel: __("Reference"), required: true,
			}),
		];
		if (document.history) {
			fields.push(
				{ fieldtype: "Select", fieldname: "revision", label: __("Pinned Revision"),
					options: ["", ...document.history.map(({ name, number }) => ({
						value: name, label: __("Revision {0}", [number]),
					}))] },
				{ fieldtype: "Check", fieldname: "evidence", label: __("Evidence") },
			);
		}
		const dialog = showDialog(__("Add Reference"), fields, __("Add Reference"), save);
		if (records.length) {
			const list = dialog.fields_dict.related_records.$wrapper;
			$("<strong>").text(__("Related Records")).appendTo(list);
			for (const reference of records) {
				const row = $("<div>", { class: "dms-reference-entry d-flex justify-content-between align-items-center" }).appendTo(list);
				$("<span>").text(__("{0}: {1}", [__(reference.doctype), reference.name])).appendTo(row);
				if (!reference.can_remove) continue;
				const label = __("Remove link to {0}", [reference.name]);
				const button = $("<button>", {
					type: "button", class: "btn btn-default btn-xs btn-icon",
					"data-action": "unlink-reference", "aria-label": label, title: label,
				}).append($("<i>", { class: "fa fa-unlink", "aria-hidden": "true" })).appendTo(row);
				button.on("click", () => frappe.confirm(__("Remove the link to {0}?", [reference.name]), async () => {
					dialog.disable_primary_action();
					button.prop("disabled", true);
					try {
						await unlink(reference);
						dialog.hide();
					} catch (error) {
						if (!error?.responseJSON) showError();
					} finally {
						button.prop("disabled", false);
						dialog.enable_primary_action();
					}
				}));
			}
		}
		dialog.show();
	}

	function addReference(document, revision, afterSave) {
		referenceDialog(document, async (values) => {
			await api("link", {
				document: document.name,
				target_doctype: values.target_doctype,
				target_name: values.target_name,
				revision: values.revision,
				relation: values.evidence ? "Evidence" : "Related",
			}, "POST");
			await afterSave(document.name, revision);
		}, async (reference) => {
			await api("unlink", { document: document.name, reference: reference.id }, "POST");
			await afterSave(document.name, revision);
		});
	}

	function editTags(settings, tags, save) {
		const assigned = new Set(tags.map(({ name }) => name));
		const choices = (settings.tags || []).filter((tag) => tag.is_active || assigned.has(tag.name));
		const dialog = showDialog(__("Edit Tags"), [
			{ fieldtype: "MultiSelectList", fieldname: "tags", label: __("Tags"),
				placeholder: __("Select Tags"), input_class: "w-100 dms-tag-picker",
				default: [...assigned],
				get_data: (text = "") => choices.filter(({ name }) => name.toLowerCase().includes(text.toLowerCase()))
					.map(({ name }) => ({ label: name, value: name, description: "" })),
			},
		], __("Save"), (values) => save(new Set(values.tags || []), assigned));
		dialog.show();
	}

	function standaloneDetails(settings, payload) {
		const { party_type, party_name, tags = [] } = payload.values;
		const tagOptions = new Map((settings.tags || []).map(tag => [tag.name, tag]));
		const canEditReference = ["party_type", "party_name"].every(key => payload.editable.includes(key));
		return {
			tags: tags.filter(row => row.tag).map(({ tag }) => tagOptions.get(tag) || { name: tag }),
			references: party_type && party_name ? [{
				doctype: party_type, name: party_name, can_remove: canEditReference,
			}] : [],
			canEditReference,
		};
	}

	function standaloneActions(settings, selected, payload, detail, afterSave) {
		const result = [];
		const save = async (changes) => {
			await consoleRequest("edit_document", {
				document: selected.name, changes: JSON.stringify(changes), expected: payload.stamp,
			}, "POST");
			await afterSave(selected.name, selected.revision);
		};
		if (payload.editable.includes("tags")) {
			const existing = new Map(payload.values.tags.map(row => [row.tag, row]));
			result.push({ key: "edit-tags", label: __("Edit Tags"), icon: "fa-tags",
				run: () => editTags(settings, detail.tags, selected => save({
					tags: [...selected].map(tag => existing.get(tag) || { tag }),
				})),
			});
		}
		if (detail.canEditReference) {
			result.push({ key: "reference", label: __("Add Reference"), icon: "fa-link",
				run: () => referenceDialog(detail, values => save({
					party_type: values.target_doctype, party_name: values.target_name,
				}), () => save({ party_type: null, party_name: null })),
			});
		}
		return result;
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
					await afterSave(detail.name, revision.name, true);
				});
			} catch (error) {
				reportWorkflowError(error);
			}
		});
	}

	const operationIds = new Map();
	function revisionOperation(detail, revision, afterSave, name, routeArgs = null) {
		return async () => {
			const key = `${revision.name}:${name}:${routeArgs?.transition_uuid || routeArgs?.expected_workflow || ""}`;
			if (!operationIds.has(key)) operationIds.set(key, crypto.randomUUID());
			try {
				await api(name, {
					revision: revision.name, operation_id: operationIds.get(key), ...routeArgs,
				}, "POST");
			} catch (error) {
				if (routeArgs) {
					try {
						await afterSave(detail.name, revision.name);
					} catch {
						// Frappe already displays the original server error.
					}
				}
				throw error;
			}
			operationIds.delete(key);
			await afterSave(detail.name, revision.name);
		};
	}

	function actions(settings, detail, revision, afterSave) {
		const result = [];
		const add = (key, label, icon, run) => result.push({ key, label, icon, run });
		if (detail.can_revise) add("new-revision", __("New Revision"), "fa-upload", () => uploadRevision(settings, detail, afterSave));
		if (detail.can_edit_tags) {
			add("edit-tags", __("Edit Tags"), "fa-tags", () => editTags(settings, detail.tags, async (selected, assigned) => {
				await consoleRequest("update_tags", {
					document: detail.name,
					add: JSON.stringify([...selected].filter(tag => !assigned.has(tag))),
					remove: JSON.stringify([...assigned].filter(tag => !selected.has(tag))),
				}, "POST");
				await afterSave(detail.name, revision.name);
			}));
			add("reference", __("Add Reference"), "fa-link", () => addReference(detail, revision.name, afterSave));
		}
		if (detail.can_edit_tags && [revision.preview_status, revision.ocr_status].includes("Failed")) {
			add("retry-processing", __("Retry Processing"), "fa-refresh", revisionOperation(detail, revision, afterSave, "retry_processing"));
		}
		if (revision.can_discard) {
			add("discard", revision.state === "Awaiting Effective Date" ? __("Discard") : __("Discard Draft"), "fa-trash", () => frappe.confirm(__("Discard this working revision?"), () => {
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
		add("copy-link", __("Copy Link"), "fa-clipboard", () => copyLink(detail.name, item.name, page));
		if (detail.can_share && detail.effective?.name === item.name) {
			add("external-links", __("External share links"), "fa-share-alt",
				() => tools.manageShares({ name: detail.name, revision: item.name }));
		}
		if (item.sealed_at) {
			add("archive-export", __("Export ZIP"), "fa-file-archive-o",
				() => tools.exportZip([{ document: detail.name, revision: item.name }]));
		}
		available.push({ key: "download", label: __("Download Original File"), icon: "fa-download",
			href: revisionUrl(item.name, "original") });
		if (detail.can_edit_tags) {
			add("trash", __("Move to Trash"), "fa-trash-o", () => tools.moveToTrash(detail.name));
		}
		return available;
	}

	function workflowActions(detail, item, afterSave) {
		if (!detail || !item) return [];
		const actions = (item.approval_actions || []).map((action) => ({
			key: `vote-${action.transition_uuid}`,
			label: action.label,
			html: frappe.dinext.workflowTransitionLabel(action, action.label),
			run: () => vote(action, detail, item, afterSave),
		}));
		const addLifecycle = (key, label, transition, icon, run) => {
			const styled = $(frappe.dinext.workflowTransitionLabel(transition, label));
			if (!styled.find("svg").length) {
				$("<i>", { class: "fa " + icon, "aria-hidden": "true" }).prependTo(styled);
			}
			actions.unshift({ key, label, html: styled.prop("outerHTML"), run });
		};
		if (item.can_request_review) {
			const starts = item.review_transitions || [item.review_transition];
			for (const transition of [...starts].reverse()) {
				const key = starts.length === 1 ? "review" : "review-" + transition.transition_uuid;
				addLifecycle(key, __(transition.action), transition, "fa-paper-plane-o", () =>
					frappe.dinext.withWorkflowComment(transition, comment =>
						revisionOperation(detail, item, afterSave, "request_review", {
							expected_workflow: item.review_workflow, transition_uuid: transition.transition_uuid, comment,
						})()));
			}
		} else if (item.can_submit) {
			addLifecycle("submit", __("Submit", null, "Dinext DMS Revision"), { action: "Submit", next_state: "Submitted" },
				"fa-check", revisionOperation(detail, item, afterSave, "submit_revision", {}));
		}
		return actions;
	}

	const utilityButtons = (actions) => `
			<template v-for="action in ${actions}" :key="action.key">
				<a v-if="action.href" :href="action.href" target="_blank" rel="noopener"
					class="btn btn-download dms-icon-btn" :data-action="action.key"
					:title="action.label" :aria-label="action.label"><i class="fa" :class="action.icon" aria-hidden="true"></i></a>
				<button v-else type="button" class="btn dms-icon-btn"
					:class="action.key === 'copy-link' ? 'btn-copy-link' : 'btn-default'"
					:data-action="action.key" :title="action.label" :aria-label="action.label"
					:disabled="busy" @click="runAction(action.run)"><i class="fa" :class="action.icon" aria-hidden="true"></i></button>
			</template>
	`;

	const actionTemplate = `
		<div v-if="currentRevision?.routing_error" class="dms-routing-error text-danger" role="status">
			{{ currentRevision.routing_error }}
		</div>
		<div v-if="discardActions.length || workflowActions.length || workflowHelpAvailable" class="dms-sidebar-workflow">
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
			<button v-for="action in discardActions" :key="action.key" type="button" class="btn btn-default"
				:data-action="action.key" :title="action.label" :aria-label="action.label"
				:disabled="busy" @click="runAction(action.run)">
				<span class="dinext-workflow-transition">
					<i class="fa" :class="action.icon" aria-hidden="true"></i>
					{{ action.label }}
				</span>
			</button>
			<button v-if="workflowHelpAvailable" type="button" class="btn btn-default dms-icon-btn"
				data-action="workflow-help" :aria-label="__('Help')" :title="__('Help')"
				:disabled="busy" @click="runAction(openWorkflowHelp)" v-html="workflowHelpIcon"></button>
		</div>
		<div class="dms-sidebar-utilities">
			${utilityButtons("utilityActions")}
			<div v-if="edgeActions.length" class="dms-sidebar-edge-actions">
				${utilityButtons("edgeActions")}
			</div>
		</div>
	`;

	function createFromDesk(mode = "1") {
		const url = new URL(documentUrl(), window.location.origin);
		url.searchParams.set("create", mode);
		window.location.assign(url.href);
	}

	frappe.provide("frappe.dinext_dms");
	frappe.dinext_dms.documentCard = {
		request, api, consoleRequest, documentUrl, present, showDialog, showError, upload,
		shareMethods, revisionLabel, documentActions, workflowActions, createFromDesk, actionTemplate,
		relatedRecords, standaloneDetails, standaloneActions,
	};
})();
