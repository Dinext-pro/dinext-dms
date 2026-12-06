(() => {
	const request = (module, name, args = {}, type = "GET") =>
		frappe.call({ method: `dinext_dms.${module}.${name}`, args, type }).then(({ message }) => message);
	const api = (name, args, type) => request("api", name, args, type);
	const consoleRequest = (name, args, type) => request("console", name, args, type);

	// Card operations render errors in their own controls, including when Desk would show a global dialog.
	async function cardRequest(method, args, { write = false, signal } = {}) {
		const params = new URLSearchParams(Object.entries(args).filter(([, value]) => value != null));
		const response = await fetch("/api/method/" + method + (write ? "" : "?" + params), {
			method: write ? "POST" : "GET", signal, cache: "no-store",
			headers: { Accept: "application/json", ...(write ? { "X-Frappe-CSRF-Token": frappe.csrf_token } : {}) },
			body: write ? params : undefined,
		});
		const result = await response.json().catch(() => null);
		if (response.ok && result && Object.hasOwn(result, "message") && !result.exc_type) return result.message;
		if (response.status === 401 || result?.session_expired) frappe.app.handle_session_expired();
		throw Object.assign(new Error("DMS card request failed"), { status: response.status, responseJSON: result });
	}

	function parseJSON(value) {
		try { return JSON.parse(value); } catch { return null; }
	}

	function failureMessage(error, fallback) {
		const data = error?.responseJSON;
		const messages = parseJSON(data?._server_messages);
		const template = document.createElement("template");
		const text = value => {
			template.innerHTML = typeof value === "string" ? value : "";
			return template.content.textContent.trim();
		};
		const reasons = Array.isArray(messages)
			? messages.map(entry => text((parseJSON(entry) || entry)?.message || entry)).filter(Boolean)
			: [];
		return reasons.join("\n") || text(data?._error_message) || fallback;
	}

	function unconfirmed(error) {
		return !error.status || error.status >= 500 || error.status < 400;
	}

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
				throw Object.assign(new Error("Upload failed"), {
					status: response.status, type: result?.exc_type, responseJSON: result,
				});
			}
			return result.message;
		};
	}

	const folderQuery = "dinext_dms.folders.get_folder_options";

	function folderField(defaultValue = "") {
		return {
			fieldname: "folder", fieldtype: "Link", options: "File", label: __("Folder"),
			default: defaultValue, only_select: 1, get_query: () => ({ query: folderQuery }),
		};
	}

	function upload(settings, afterSave, context, folder = "") {
		let selectedFiles = [];
		let creationFields;
		const requests = new Map();
		const fields = [
			{ fieldtype: "Data", fieldname: "title", label: __("Title"), reqd: 1 },
			{ fieldtype: "Select", fieldname: "category", label: __("Category"),
				options: ["", ...settings.categories.map(({ name }) => name)], reqd: 1, onchange: updateFolderField },
			{ fieldtype: "Select", fieldname: "company", label: __("Company"),
				options: context?.company ? [context.company] : ["", ...settings.companies],
				default: context?.company, read_only: Boolean(context?.company), reqd: 1, onchange: updateFolderField },
			...(context ? [] : frappe.dinext_dms.targetPicker.fields({
				typeName: "primary_doctype", typeLabel: __("Primary Context Type"),
				recordName: "primary_name", recordLabel: __("Primary Context"),
			})),
			folderField(folder),
			{ fieldtype: "Button", fieldname: "choose_original", label: __("Upload"), click: selectOriginal },
			{ fieldtype: "HTML", fieldname: "original" },
		];
		function getFields(category, company) {
			if (creationFields?.category !== category || creationFields?.company !== company) {
				const promise = consoleRequest("get_creation_fields", { category, company });
				creationFields = { category, company, promise };
				promise.catch(() => { if (creationFields?.promise === promise) creationFields = null; });
			}
			return creationFields.promise;
		}

		async function updateFolderField() {
			const form = this.layout;
			if (!form?.fields_dict.folder) return;
			const category = form.get_value("category");
			const company = form.get_value("company");
			form.set_df_property("folder", "reqd", 0);
			if (!category || !company) return;
			try {
				const pending = getFields(category, company);
				const meta = await pending;
				if (creationFields?.promise !== pending || category !== form.get_value("category")
					|| company !== form.get_value("company")) return;
				const editable = meta.editable.includes("folder");
				form.set_df_property("folder", "hidden", Number(!editable));
				form.set_df_property("folder", "reqd", Number(editable && meta.required.includes("folder")));
				if (!editable && form.get_value("folder")) await form.set_value("folder", "");
			} catch {
				// Saving requests the current field permissions again after a failed lookup.
			}
		}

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

		async function saveFiles(values, fieldValues = {}, completeDetails) {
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
				} catch (error) {
					if (completeDetails && error.type === "MandatoryError") {
						await completeDetails(file);
						return false;
					}
					failed.push(failureMessage(error, file.name));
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
			const meta = await getFields(values.category, values.company);
			const payload = { ...meta, values: { ...meta.values } };
			const initialFields = {};
			if (values.folder && !payload.editable.includes("folder")) {
				status.textContent = __("Folder is unavailable for this document.");
				return false;
			}
			if ((values.folder || folder) && payload.editable.includes("folder")) {
				initialFields.folder = values.folder || null;
				payload.values.folder = initialFields.folder;
			}
			const completeDetails = async file => {
				payload.values.title = selectedFiles.length === 1 ? values.title : file.name.replace(/\.[^.]+$/, "");
				await frappe.dinext_dms.documentLayout.edit(payload, null, async fields => {
					if (await saveFiles(values, { ...initialFields, ...fields }) === false) throw new Error("Upload failed");
					dialog.hide();
				}, true);
				return false;
			};
			const missing = payload.required.some(key => payload.values[key] == null || payload.values[key] === ""
				|| Array.isArray(payload.values[key]) && !payload.values[key].length);
			return missing ? completeDetails(selectedFiles[0]) : saveFiles(values, initialFields, completeDetails);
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

	class WorkflowFeedback extends Error {
		constructor(message, closed = false) {
			super(message);
			this.closed = closed;
		}
	}

	function workflowCommand(transition, submit, report, fallback) {
		function message(error) {
			return error instanceof WorkflowFeedback ? error.message : failureMessage(error, fallback);
		}
		return async () => {
			report("");
			try {
				const dialog = transition ? await frappe.dinext.withWorkflowComment(transition, submit) : await submit("");
				if (!dialog?.primary_action) return;
				const apply = dialog.primary_action;
				const alert = $("<div>", {
					class: "alert alert-danger dms-card-feedback", role: "alert", "data-dms-vote-error": "",
				}).hide().prependTo(dialog.$body);
				dialog.set_primary_action(dialog.primary_action_label, async (values) => {
					alert.hide();
					try {
						await apply.call(dialog, values);
					} catch (error) {
						alert.text(message(error)).show();
						if (error.closed) {
							dialog.get_primary_btn().hide();
							dialog.fields_dict.comment?.$input.prop("readonly", true);
						}
					}
				});
			} catch (error) {
				report(message(error));
			}
		};
	}

	function workflowRequest(method, args, write = false) {
		const name = "dinext_common.workflow_approval.api." + method;
		const options = frappe.dinext.prepareWorkflowRequest?.(name, args) || args;
		return cardRequest(name, options, { write });
	}

	// The task can be reached through several transitions and reopened dialogs.
	const unconfirmedVotes = new Map();

	function vote(action, refresh, report) {
		const { normalizeWorkflowComment, runWorkflowOperation } = frappe.dinext;
		const taskName = action.task_name;
		const key = JSON.stringify([frappe.session.user, frappe.boot.user?.impersonated_by, taskName]);
		let lastAttempt;
		const retryMessage = () => new WorkflowFeedback(__("The vote could not be confirmed. The task is open. You can retry."));
		const checkMessage = () => new WorkflowFeedback(__("The vote could not be confirmed. Check the task again before retrying."));
		const waitMessage = () => new WorkflowFeedback(__("Workflow action is still being processed. Check its status before retrying."));

		async function closeTask(error) {
			unconfirmedVotes.delete(key);
			await refresh();
			throw new WorkflowFeedback(failureMessage(error, __("The approval task is no longer available.")), true);
		}

		async function verifyTask(attempt) {
			let state;
			try {
				state = await workflowRequest("get_vote_status", { task_name: taskName });
			} catch (error) {
				if ([403, 404].includes(error.status)) return closeTask();
				throw checkMessage();
			}
			if (state?.pending_submission) throw waitMessage();
			if (!state?.status || !state.round_status) throw checkMessage();
			if (state.submission_status === "Failed" || state.status !== "Working" || state.round_status !== "Open") {
				return closeTask();
			}
			attempt.needsCheck = false;
			throw retryMessage();
		}

		async function submit(comment) {
			const pending = unconfirmedVotes.get(key);
			if (pending?.needsCheck) return verifyTask(pending);
			const normalized = normalizeWorkflowComment(comment);
			const previous = pending || lastAttempt;
			const transition = action.transition_uuid;
			const attempt = lastAttempt = previous?.transition === transition && previous.comment === normalized
				? previous : { transition, comment: normalized, id: crypto.randomUUID() };
			let result;
			try {
				result = await runWorkflowOperation(null, () => workflowRequest("vote", {
					task_name: taskName, transition_uuid: transition, comment, request_id: attempt.id,
				}, true));
			} catch (error) {
				if (unconfirmed(error)) {
					attempt.needsCheck = true;
					unconfirmedVotes.set(key, attempt);
					return verifyTask(attempt);
				}
				if ([403, 404, 409].includes(error.status) || error.responseJSON?.exc_type === "WorkflowApprovalConflictError") {
					return closeTask(error);
				}
				unconfirmedVotes.delete(key);
				await refresh();
				throw error;
			}
			if (!result || result.pending_submission) {
				attempt.needsCheck = true;
				unconfirmedVotes.set(key, attempt);
				throw waitMessage();
			}
			unconfirmedVotes.delete(key);
			await refresh();
		}

		return workflowCommand(action, submit, report, __("The workflow action could not be applied. Try again."));
	}

	const operationIds = new Map();
	function revisionOperation(detail, revision, afterSave, name, routeArgs = null, module = "api") {
		return async () => {
			const key = `${revision.name}:${name}:${routeArgs?.transition_uuid || routeArgs?.expected_workflow || ""}`;
			if (!operationIds.has(key)) operationIds.set(key, crypto.randomUUID());
			try {
				const args = { revision: revision.name, operation_id: operationIds.get(key), ...routeArgs };
				if (routeArgs) {
					await cardRequest(`dinext_dms.${module}.${name}`, args, { write: true });
				} else {
					await api(name, args, "POST");
				}
			} catch (error) {
				if (routeArgs && (unconfirmed(error) || [403, 404, 409].includes(error.status)
					|| error.responseJSON?.exc_type === "ApprovalRouteChanged")) {
					await afterSave(detail.name, revision.name);
					const fallback = unconfirmed(error)
						? __("The workflow result could not be confirmed. Check this revision before trying again.")
						: __("The workflow action has changed. Check the current revision.");
					throw new WorkflowFeedback(failureMessage(error, fallback), true);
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
		}
		if (detail.can_edit_references) {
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

	function workflowActions(detail, item, refresh, report) {
		if (!detail || !item) return [];
		const actions = (item.approval_actions || []).map((action) => ({
			key: `vote-${action.transition_uuid}`,
			label: action.label,
			html: frappe.dinext.workflowTransitionLabel(action, action.label),
			run: vote(action, refresh, report),
		}));
		const addLifecycle = (key, label, transition, icon, run) => {
			const styled = $(frappe.dinext.workflowTransitionLabel(transition, label));
			if (!styled.find("svg").length) {
				$("<i>", { class: "fa " + icon, "aria-hidden": "true" }).prependTo(styled);
			}
			actions.unshift({ key, label, html: styled.prop("outerHTML"), run });
		};
		const acknowledgment = item.acknowledgment_transitions || [];
		for (const transition of [...acknowledgment].reverse()) {
			const key = acknowledgment.length === 1 ? "acknowledgment" : "acknowledgment-" + transition.transition_uuid;
			addLifecycle(key, __(transition.action), transition, "fa-paper-plane-o",
				workflowCommand(transition, comment => revisionOperation(detail, item, refresh, "start", {
					expected_workflow: item.acknowledgment_workflow, transition_uuid: transition.transition_uuid, comment,
				}, "acknowledgment")(), report, __("The workflow could not be started. Try again.")));
		}
		if (item.can_request_review) {
			const starts = item.review_transitions || [item.review_transition];
			for (const transition of [...starts].reverse()) {
				const key = starts.length === 1 ? "review" : "review-" + transition.transition_uuid;
				addLifecycle(key, __(transition.action), transition, "fa-paper-plane-o",
					workflowCommand(transition, comment => revisionOperation(detail, item, refresh, "request_review", {
						expected_workflow: item.review_workflow, transition_uuid: transition.transition_uuid, comment,
					})(), report, __("The workflow could not be started. Try again.")));
			}
		} else if (item.can_submit) {
			const transition = { action: "Submit", next_state: "Submitted" };
			addLifecycle("submit", __("Submit", null, "Dinext DMS Revision"), transition, "fa-check",
				workflowCommand(null, revisionOperation(detail, item, refresh, "submit_revision", {}),
					report, __("The revision could not be submitted. Try again.")));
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
		<div v-if="workflowError || currentRevision?.routing_error || workflowActionsError"
			data-dms-workflow-error class="alert alert-danger dms-card-feedback" role="alert">
			<div v-if="workflowError || currentRevision?.routing_error">
				{{ workflowError || currentRevision.routing_error }}
			</div>
			<div v-if="workflowActionsError">
				{{ __("Workflow actions could not be loaded.") }}
				<button type="button" class="btn btn-default btn-sm" data-action="retry-workflow-actions"
					:disabled="busy" @click="retryWorkflowActions">{{ __("Retry loading") }}</button>
			</div>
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
		request, api, consoleRequest, cardRequest, failureMessage, unconfirmed,
		documentUrl, present, showDialog, showError, upload, folderField, folderQuery,
		shareMethods, revisionLabel, documentActions, workflowActions, createFromDesk, actionTemplate,
		relatedRecords, standaloneDetails, standaloneActions,
	};
})();
