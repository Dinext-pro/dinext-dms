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
			sealed: Boolean(revision.sealed_at),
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

	function loadScript(path) {
		return new Promise((resolve, reject) => {
			const script = document.createElement("script");
			const url = new URL(path, window.location.origin);
			url.searchParams.set("v", window.dev_server ? Date.now() : window._version_number);
			script.src = url.href;
			script.onload = resolve;
			script.onerror = reject;
			document.head.append(script);
		});
	}

	async function prepare() {
		await loadScript("/assets/dinext_dms/js/native_features.js");
		await Promise.all([
			window.Vue?.compile || loadScript("/assets/frappe/node_modules/vue/dist/vue.global.prod.js"),
			window.LoanManagerPdfSearchViewer?.version === "5.7.284-9" ||
				loadScript("/assets/document_management/js/pdf_search_viewer.v5_7_284_9.js"),
			frappe.require("/assets/dinext_dms/css/document_console.css"),
		]);
	}

	function setupSearchToolbar(Vue, selectedDoc, isFullscreen, closeDocument) {
		const { computed, onMounted, onUnmounted, ref, shallowRef, watch, watchEffect } = Vue;
		const anchor = ref(null);
		const target = shallowRef(null);
		const button = ref(null);
		const controlsId = ref(null);
		const smallScreen = ref(false);
		const scrolled = ref(false);
		const hovered = ref(false);
		const focused = ref(false);
		const manual = ref(null);
		const expanded = ref(true);
		const compactLayout = ref(false);
		const automaticCompact = computed(() => scrolled.value || Boolean(selectedDoc.value));
		const compact = computed(() => automaticCompact.value || (smallScreen.value && manual.value === "closed"));
		const wantedOpen = computed(() => !compact.value || (smallScreen.value
			? manual.value === "open" : hovered.value || focused.value));
		const label = computed(() => expanded.value ? __("Collapse search") : __("Expand search"));
		const openDelay = 120;
		const closeDelay = 220;
		const motionDuration = 180;

		let toolbar;
		let app;
		let listeners;
		let observer;
		let childrenObserver;
		let frame;
		let motionTimer;
		let assignedId = false;
		let suppressHover = false;
		let lowerRows = [];

		watch(automaticCompact, () => { manual.value = null; });
		watch(compact, (value, _, cleanup) => {
			const timer = setTimeout(() => { compactLayout.value = value; }, value ? closeDelay : openDelay);
			cleanup(() => clearTimeout(timer));
		});

		function dismissMenu() {
			const menu = toolbar?.querySelector(".categories-dropdown-menu, .tags-dropdown-menu");
			menu?.parentElement.querySelector(":scope > button")?.click();
		}

		watch(wantedOpen, (value, _, cleanup) => {
			if (expanded.value === value) return;
			const timer = setTimeout(() => {
				if (!value) dismissMenu();
				expanded.value = value;
			}, value ? openDelay : closeDelay);
			cleanup(() => clearTimeout(timer));
		});

		function collapse() {
			dismissMenu();
			suppressHover = hovered.value || toolbar.matches(":hover");
			hovered.value = false;
			focused.value = false;
			if (smallScreen.value) manual.value = "closed";
		}

		function toggleSearch() {
			if (wantedOpen.value) collapse();
			else manual.value = "open";
		}

		onMounted(() => {
			toolbar = anchor.value?.closest(".paperless-toolbar");
			app = toolbar?.closest(".paperless-app");
			const searchBox = toolbar?.querySelector(":scope > .search-box");
			const search = searchBox?.querySelector("input");
			const list = app?.querySelector(":scope > .paperless-main > .paperless-content");
			if (!search || !list) return;

			const owner = toolbar.ownerDocument;
			const win = owner.defaultView;
			const screen = win.matchMedia("(max-width: 992px)");
			const reducedMotion = win.matchMedia("(prefers-reduced-motion: reduce)");
			listeners = new AbortController();
			const { signal } = listeners;
			const host = owner.createElement("span");
			host.className = "dms-search-toggle-host";
			searchBox.after(host);
			target.value = host;
			assignedId = !toolbar.id;
			if (assignedId) toolbar.id = "dms-document-search";
			controlsId.value = toolbar.id;

			const updateScreen = () => {
				smallScreen.value = screen.matches;
				manual.value = null;
			};
			updateScreen();
			screen.addEventListener("change", updateScreen, { signal });

			function updateTabOrder() {
				for (const child of toolbar.children) {
					child.inert = !expanded.value && lowerRows.includes(child);
				}
			}

			function measureRows() {
				if (!toolbar.clientWidth) return;
				const first = searchBox.getBoundingClientRect();
				const row = [];
				const remainder = [];
				for (const child of toolbar.children) {
					const box = child.getBoundingClientRect();
					if (!box.height) continue;
					(box.top < first.bottom && box.bottom > first.top ? row : remainder).push({ child, box });
				}

				lowerRows = remainder.map(({ child }) => child);
				if (!expanded.value && lowerRows.some((child) => child.contains(owner.activeElement))) {
					(button.value || search).focus({ preventScroll: true });
				}
				updateTabOrder();

				const top = toolbar.getBoundingClientRect().top;
				const styles = win.getComputedStyle(toolbar);
				const padding = parseFloat(styles.paddingBottom) + parseFloat(styles.borderBottomWidth);
				const firstBottom = Math.max(first.bottom, ...row.map(({ box }) => box.bottom));
				const fullBottom = Math.max(firstBottom, ...remainder.map(({ box }) => box.bottom));
				app.style.setProperty("--dms-search-row-height", `${Math.ceil(firstBottom - top + padding)}px`);
				app.style.setProperty("--dms-search-full-height", `${Math.ceil(fullBottom - top + padding)}px`);
			}

			function scheduleMeasurement() {
				win.cancelAnimationFrame(frame);
				frame = win.requestAnimationFrame(measureRows);
			}

			observer = new win.ResizeObserver(scheduleMeasurement);
			function observeControls() {
				observer.disconnect();
				observer.observe(toolbar);
				for (const child of toolbar.children) observer.observe(child);
				scheduleMeasurement();
			}
			childrenObserver = new win.MutationObserver(observeControls);
			childrenObserver.observe(toolbar, { childList: true });
			observeControls();

			list.addEventListener("scroll", () => {
				if (!list.getClientRects().length) return;
				if (list.scrollTop >= 24) scrolled.value = true;
				else if (list.scrollTop <= 0) scrolled.value = false;
			}, { passive: true, signal });

			toolbar.addEventListener("pointerover", (event) => {
				if (event.pointerType === "mouse" && !suppressHover) hovered.value = true;
			}, { signal });
			toolbar.addEventListener("pointerleave", () => {
				hovered.value = false;
				suppressHover = false;
			}, { signal });
			toolbar.addEventListener("focusin", () => { focused.value = true; }, { signal });
			toolbar.addEventListener("focusout", (event) => {
				if (!toolbar.contains(event.relatedTarget)) focused.value = false;
			}, { signal });

			toolbar.addEventListener("click", (event) => {
				// Switching views with the mouse leaves DOM focus on the button.
				if (event.detail > 0 && event.target.closest(".view-toggles button")) focused.value = false;
			}, { signal });
			toolbar.addEventListener("keydown", (event) => {
				if (event.key !== "Escape") focused.value = true;
			}, { signal });

			toolbar.addEventListener("input", (event) => {
				if (event.target === search && !event.isComposing && smallScreen.value && selectedDoc.value) {
					closeDocument();
				}
			}, { signal });

			owner.addEventListener("keydown", (event) => {
				if (event.key !== "Escape" || event.defaultPrevented || isFullscreen.value ||
					!expanded.value || (!compact.value && !smallScreen.value) || !toolbar.getClientRects().length) return;
				const inOverlay = compact.value && (app.contains(event.target) || event.target === owner.body);
				if (!toolbar.contains(event.target) && !inOverlay) return;

				event.preventDefault();
				(button.value || search).focus({ preventScroll: true });
				collapse();
			}, { signal });

			watch(expanded, () => {
				clearTimeout(motionTimer);
				if (!reducedMotion.matches) {
					toolbar.dataset.dmsSearchAnimating = "";
					motionTimer = setTimeout(() => { delete toolbar.dataset.dmsSearchAnimating; }, motionDuration);
				}
				updateTabOrder();
			});
			watchEffect(() => {
				app.dataset.dmsSearchLayout = compactLayout.value ? "compact" : "flow";
				toolbar.dataset.dmsSearchOpen = String(expanded.value);
			});
			measureRows();
		});

		onUnmounted(() => {
			if (!listeners) return;
			listeners.abort();
			observer.disconnect();
			childrenObserver.disconnect();
			toolbar.ownerDocument.defaultView.cancelAnimationFrame(frame);
			clearTimeout(motionTimer);
			for (const child of lowerRows) child.inert = false;
			target.value?.remove();
			delete app.dataset.dmsSearchLayout;
			delete toolbar.dataset.dmsSearchOpen;
			delete toolbar.dataset.dmsSearchAnimating;
			app.style.removeProperty("--dms-search-row-height");
			app.style.removeProperty("--dms-search-full-height");
			if (assignedId) toolbar.removeAttribute("id");
		});

		return { anchor, target, button, controlsId, expanded, smallScreen, label, toggleSearch };
	}

	function setup({ Vue, documents, categories, tags, selected_doc, loading, filters, view_mode, is_fullscreen, manage_share_links }) {
		const { computed, ref } = Vue;
		const defaultFilters = {
			scope: "effective", company: "", my_approvals: false,
		};
		Object.assign(filters, defaultFilters);
		const settings = ref({ companies: [] });
		const detail = ref(null);
		const revision = ref("");
		const start = ref(0);
		const next = ref(null);
		const blocked = ref(false);
		const listError = ref("");
		const detailError = ref("");
		const busy = ref(false);
		const trashMode = ref(false);
		const semanticMode = ref(false);
		const semanticAvailable = computed(() => filters.scope === "effective" && !filters.my_approvals && !trashMode.value);
		const tools = frappe.dinext_dms.documentTools({
			request, showDialog, settings: () => settings.value, documents: () => documents.value,
			selectDocument, refresh: () => fetchDocuments(), manageShares: manage_share_links,
		});
		const views = ref([]);
		const viewName = ref("");
		let listRequest = 0;
		let detailRequest = 0;
		let blockedFilterState;

		function activeFilters() {
			return {
				query: filters.search,
				categories: filters.categories,
				company: filters.company,
				tags: filters.tags,
				scope: filters.scope,
				my_approvals: filters.my_approvals,
				view_mode: view_mode.value,
			};
		}

		function sharedFilterState() {
			return JSON.stringify([filters.search, filters.categories, filters.tags]);
		}

		function blockFilters() {
			++listRequest;
			blockedFilterState = sharedFilterState();
			blocked.value = true;
			loading.value = false;
			documents.value = [];
			start.value = 0;
			next.value = null;
			listError.value = __("One or more saved filters are unavailable.");
		}

		async function fetchDocuments(offset = 0) {
			if (blocked.value) return;
			const requestId = ++listRequest;
			loading.value = true;
			listError.value = "";
			try {
				const useSemantic = semanticMode.value && semanticAvailable.value && filters.search.trim();
				const args = { filters: JSON.stringify(activeFilters()), start: offset };
				const result = trashMode.value
					? await request("trash", "list_trashed", args)
					: await consoleRequest(useSemantic ? "semantic_documents" : "list_documents", args);
				if (requestId !== listRequest) return;
				if (result.unavailable) {
					blockFilters();
					return;
				}
				listError.value = result.notice || "";
				documents.value = result.items.map((row) => {
					const view = present(row);
					return trashMode.value ? { ...view, original_download: null, can_purge: row.can_purge } : view;
				});
				start.value = offset;
				next.value = result.next;
			} catch {
				if (requestId !== listRequest) return;
				documents.value = [];
				start.value = 0;
				next.value = null;
				listError.value = __("Failed to load documents. Please try again.");
			} finally {
				if (requestId === listRequest) loading.value = false;
			}
		}

		function changeFilters() {
			blocked.value = false;
			return fetchDocuments();
		}

		function loadFromConsole() {
			if (blocked.value && blockedFilterState === sharedFilterState()) return;
			return changeFilters();
		}

		const currentRevision = computed(() => detail.value?.history.find(({ name }) => name === revision.value));

		async function showRevision() {
			if (!currentRevision.value) return;
			const chosen = present(currentRevision.value, detail.value);
			const page = Number(new URLSearchParams(window.location.search).get("page"));
			if (Number.isInteger(page) && page > 0) chosen.search_page = page;

			const previous = selected_doc.value;
			if (previous?.document_download && chosen.document_download !== previous.document_download) {
				// The PDF viewer reads its source when mounted.
				previous.document_file = null;
				await Vue.nextTick();
				if (selected_doc.value !== previous || currentRevision.value?.name !== chosen.revision) return;
			}
			selected_doc.value = chosen;
		}

		async function loadDocument(name, revisionName) {
			const requestId = ++detailRequest;
			detail.value = null;
			revision.value = "";
			detailError.value = "";
			selected_doc.value = null;
			is_fullscreen.value = false;
			if (!name) return;
			try {
				const url = "/api/method/dinext_dms.console.get_document?" + new URLSearchParams({ document: name });
				const response = await fetch(url, { cache: "no-store" });
				if (!response.ok) throw new Error("Document unavailable");
				const { message: result } = await response.json();
				if (requestId !== detailRequest) return;
				const chosen = result.history.find(({ name }) => name === revisionName) ||
					result.effective || result.working || result.history[0];
				if (!chosen) throw new Error("Revision unavailable");
				detail.value = result;
				revision.value = chosen.name;
				await showRevision();
			} catch {
				if (requestId === detailRequest) detailError.value = __("Document is unavailable.");
			}
		}

		function setDocumentUrl(name) {
			const url = documentUrl(name);
			if (window.location.pathname + window.location.search !== url) {
				window.history.replaceState(window.history.state, "", url);
			}
		}

		function selectDocument(document, revisionName = document?.revision) {
			if (trashMode.value && document) return tools.trashActions(document);
			setDocumentUrl(document?.name);
			return loadDocument(document?.name, revisionName);
		}

		async function afterSave(name, revisionName) {
			if (window.location.pathname !== documentUrl()) return;
			setDocumentUrl(name);
			await Promise.all([loadDocument(name, revisionName), fetchDocuments(start.value)]);
		}

		function revisionLabel(item) {
			let label = __("Revision {0}", [item.number]) + " · " + __(item.state);
			if (item.name === detail.value.effective?.name) label += " · " + __("Effective Revision");
			if (item.name === detail.value.working?.name) label += " · " + __("Working Revision");
			return label;
		}

		const availableActions = computed(() => {
			const item = currentRevision.value;
			const parent = detail.value;
			if (!item || !parent) return [];
			const available = actions(settings.value, parent, item, afterSave);
			available.push({ key: "chat", label: text.chat, icon: "fa-comment-o",
				run: () => tools.openChat(parent.name, item.name) });
			if (item.sealed_at) {
				available.push({ key: "archive-export", label: text.exportZip, icon: "fa-file-archive-o",
					run: () => tools.exportZip([{ document: parent.name, revision: item.name }]) });
			}
			if (parent.can_share && parent.effective?.name === item.name) {
				available.push({ key: "external-links", label: text.externalLinks, icon: "fa-external-link",
					run: () => tools.manageShares({ name: parent.name, revision: item.name }) });
			}
			if (parent.can_edit_tags) {
				available.push({ key: "trash", label: text.moveToTrash, icon: "fa-trash-o",
					run: () => tools.moveToTrash(parent.name) });
			}
			return available;
		});
		const workflowActions = computed(() => (currentRevision.value?.approval_actions || []).map((action) => ({
			key: `vote-${action.transition_uuid}`,
			label: action.label,
			html: frappe.dinext.workflowTransitionLabel(action, action.label),
			run: () => vote(action, detail.value, currentRevision.value, afterSave),
		})));

		async function runAction(run) {
			busy.value = true;
			try {
				await run();
			} catch {
				showError();
			} finally {
				busy.value = false;
			}
		}

		function openReferenceDialog() {
			return runAction(() => addReference(settings.value, detail.value, afterSave));
		}

		async function fetchViews() {
			try {
				views.value = await consoleRequest("list_saved_views");
			} catch {
				views.value = [];
			}
		}

		const selectedView = computed(() => views.value.find(({ name }) => name === viewName.value));

		function resetFilters() {
			viewName.value = "";
			Object.assign(filters, defaultFilters, { search: "", categories: [], tags: [] });
			changeFilters();
		}

		function applyView() {
			const view = selectedView.value;
			if (!view) {
				resetFilters();
				return;
			}
			selectDocument(null);
			if (!view.filters) {
				blockFilters();
				return;
			}
			const values = view.filters;
			Object.assign(filters, {
				search: values.query, categories: values.categories, tags: values.tags,
				scope: values.scope, company: values.company || "", my_approvals: values.my_approvals === true,
			});
			view_mode.value = values.view_mode;
			changeFilters();
		}

		function saveView() {
			frappe.prompt({
				fieldname: "view_name", fieldtype: "Data", label: __("View name"),
				default: selectedView.value?.view_name, reqd: 1,
			}, async ({ view_name }) => {
				try {
					const saved = await consoleRequest("save_saved_view", {
						view_name, filters: JSON.stringify(activeFilters()),
					}, "POST");
					viewName.value = saved.name;
					await fetchViews();
					frappe.show_alert({ message: __("View saved"), indicator: "green" });
				} catch {
					frappe.msgprint(__("The view could not be saved."));
				}
			}, __("Save current view"));
		}

		function deleteView() {
			const view = viewName.value;
			frappe.confirm(__("Delete this saved view?"), async () => {
				try {
					await consoleRequest("delete_saved_view", { view }, "POST");
					viewName.value = "";
					if (blocked.value) resetFilters();
					await fetchViews();
				} catch {
					frappe.msgprint(__("The view could not be deleted."));
				}
			});
		}

		function toggleApprovals() {
			filters.my_approvals = !filters.my_approvals;
			selectDocument(null);
			changeFilters();
		}

		async function loadSettings() {
			try {
				settings.value = await consoleRequest("options");
				categories.value = settings.value.categories;
				tags.value = settings.value.tags;
			} catch {
				listError.value = __("The document console could not be loaded.");
			}
		}

		function onShow() {
			trashMode.value = false;
			const params = new URLSearchParams(window.location.search);
			const name = params.get("document") || params.get("Doc") || params.get("doc");
			const revisionName = name === selected_doc.value?.name ? revision.value : null;
			void loadSettings();
			void fetchViews();
			void fetchDocuments(start.value);
			void loadDocument(name, revisionName);
		}

		function copyLink() {
			const link = window.location.origin + documentUrl(selected_doc.value.name);
			navigator.clipboard.writeText(link).then(() => {
				frappe.show_alert({ message: __("Link copied to clipboard!"), indicator: "green" });
			}).catch(() => frappe.msgprint(__("Could not copy link.")));
		}

		const text = {
			semantic: __("Semantic Search"),
			chat: __("Chat with Documents"),
			documentTools: __("Document Tools"),
			importZip: __("Import ZIP"),
			exportZip: __("Export ZIP"),
			externalLinks: __("External share links"),
			trash: __("Trash"),
			leaveTrash: __("Return to Documents"),
			moveToTrash: __("Move to Trash"),
			documentView: __("Document view"),
			workflow: __("Workflow"),
			addReference: __("Add Reference"),
			effectiveDocuments: __("Effective Documents"),
			archive: __("Archive"),
			workingRevisions: __("Working Revisions"),
			processingErrors: __("Processing Errors"),
			company: __("Company"),
			allCompanies: __("All Companies"),
			myApprovals: __("My Approvals"),
			savedViews: __("Saved views"),
			saveView: __("Save current view"),
			deleteView: __("Delete saved view"),
			newDocument: __("New Document"),
			resetFilters: __("Reset Filters"),
			previous: __("Previous"),
			next: __("Next"),
			yourActionRequired: __("Your action required"),
			revision: __("Revision"),
			close: __("Close"),
			noPreview: __("PDF preview is unavailable."),
			relatedRecords: __("Related Records"),
			copyLink: __("Copy Link"),
			downloadOriginal: __("Download Original File"),
		};
		const component = (template, bindings, props) => ({
			template,
			props,
			setup: () => ({ __, text, ...bindings }),
		});

		return {
			share_methods: {
				create: "dinext_dms.sharing.create_share_link",
				list: "dinext_dms.sharing.get_share_links",
				revoke: "dinext_dms.sharing.revoke_share_link",
			},
			load_documents: loadFromConsole,
			select_document: selectDocument,
			on_show: onShow,
			hide_empty_state: computed(() => !!listError.value),
			sidebar_class: "managed-sidebar",
			components: {
				status_filter: component(`
					<div class="filter-box">
						<select v-model="filters.scope" @change="changeFilters" data-fieldname="scope" :aria-label="text.documentView">
							<option value="effective">{{ text.effectiveDocuments }}</option>
							<option value="archive">{{ text.archive }}</option>
							<option value="working">{{ text.workingRevisions }}</option>
							<option value="processing_errors">{{ text.processingErrors }}</option>
						</select>
					</div>
					<div class="filter-box">
						<select v-model="filters.company" @change="changeFilters" data-fieldname="company" :aria-label="text.company">
							<option value="">{{ text.allCompanies }}</option>
							<option v-for="company in settings.companies" :key="company">{{ company }}</option>
						</select>
					</div>
				`, { filters, settings, changeFilters }),
				saved_views: component(`
					<template v-if="settings.can_save_view">
						<button type="button" class="btn-refresh" :class="{active: filters.my_approvals}"
							:aria-pressed="filters.my_approvals" :aria-label="text.myApprovals" :title="text.myApprovals" @click="toggleApprovals">
							<i class="fa fa-check-square-o" aria-hidden="true"></i>
						</button>
						<div class="filter-box saved-view-box">
							<select v-model="viewName" @change="applyView" :aria-label="text.savedViews">
								<option value="">{{ text.savedViews }}</option>
								<option v-for="view in views" :key="view.name" :value="view.name">{{ view.view_name }}</option>
							</select>
							<button class="btn-refresh" @click="saveView" :disabled="blocked" :title="text.saveView">
								<i class="fa fa-bookmark-o"></i>
							</button>
							<button v-if="viewName" class="btn-refresh" @click="deleteView" :title="text.deleteView">
								<i class="fa fa-trash"></i>
							</button>
						</div>
					</template>
				`, { settings, filters, views, viewName, blocked, applyView, saveView, deleteView, toggleApprovals }),
				toolbar_actions: {
					template: `
						<span ref="anchor" hidden></span>
						<Teleport v-if="target && smallScreen" :to="target">
							<button ref="button" type="button" class="btn-refresh dms-search-toggle"
								:aria-label="label" :title="label" :aria-expanded="expanded" :aria-controls="controlsId"
								@click="toggleSearch">
								<i class="fa" :class="expanded ? 'fa-chevron-up' : 'fa-chevron-down'"
									aria-hidden="true"></i>
							</button>
						</Teleport>
						<button v-if="settings.can_save_view && !trashMode" type="button" class="btn-refresh"
							data-dms-tool="semantic" :class="{active: semanticMode && semanticAvailable}"
							:aria-label="text.semantic" :aria-pressed="semanticMode && semanticAvailable" :title="text.semantic"
							:disabled="!semanticAvailable" @click="toggleSemantic">
							<i class="fa fa-search-plus" aria-hidden="true"></i>
						</button>
						<div v-if="settings.can_save_view" class="dropdown">
							<button type="button" class="btn-refresh dropdown-toggle" data-toggle="dropdown"
								:aria-label="text.documentTools" :title="text.documentTools" aria-haspopup="true">
								<i class="fa fa-ellipsis-h" aria-hidden="true"></i>
							</button>
							<div class="dropdown-menu">
								<button v-if="!trashMode" type="button" class="dropdown-item" data-dms-tool="chat" @click="openChat">{{ text.chat }}</button>
								<button v-if="!trashMode" type="button" class="dropdown-item" data-dms-tool="export" @click="tools.chooseExport">{{ text.exportZip }}</button>
								<button v-if="!trashMode && settings.can_create" type="button" class="dropdown-item"
									data-dms-tool="import" @click="tools.importZip">{{ text.importZip }}</button>
								<button v-if="settings.can_create" type="button" class="dropdown-item" data-dms-tool="trash"
									@click="toggleTrash">{{ trashMode ? text.leaveTrash : text.trash }}</button>
							</div>
						</div>
						<button v-if="settings.can_create && !trashMode" class="btn-upload" @click="newDocument">
							<i class="fa fa-cloud-upload"></i> {{ text.newDocument }}
						</button>
					`,
					setup() {
						return {
							...setupSearchToolbar(Vue, selected_doc, is_fullscreen, () => selectDocument(null)),
							text, settings, tools, trashMode, semanticMode, semanticAvailable,
							toggleSemantic() {
								semanticMode.value = !semanticMode.value;
								return changeFilters();
							},
							async toggleTrash() {
								trashMode.value = !trashMode.value;
								await selectDocument(null);
								return changeFilters();
							},
							openChat: () => runAction(() => tools.openChat(null, null, activeFilters())),
							newDocument: () => upload(settings.value, null, afterSave),
						};
					},
				},
				list_status: component(`
					<div v-if="listError" class="alert alert-warning" role="status">
						{{ listError }}
						<button v-if="blocked" class="btn btn-default btn-sm" @click="resetFilters">{{ text.resetFilters }}</button>
					</div>
					<div v-if="detailError" class="alert alert-warning" role="status">{{ detailError }}</div>
				`, { listError, detailError, blocked, resetFilters }),
				list_footer: component(`
					<div v-if="!loading && (start || next !== null)" class="managed-pagination">
						<button class="btn btn-default btn-sm" :disabled="!start" @click="fetchDocuments(Math.max(0, start - 25))">{{ text.previous }}</button>
						<button class="btn btn-default btn-sm" :disabled="next === null" @click="fetchDocuments(next)">{{ text.next }}</button>
					</div>
				`, { loading, start, next, fetchDocuments }),
				row_indicator: {
					...component(`
						<img v-if="view_mode === 'grid' && document.thumbnail_url && document.thumbnail_url !== failedThumbnail"
							:key="document.thumbnail_url" :src="document.thumbnail_url" class="dms-grid-thumbnail"
							alt="" loading="lazy" decoding="async" @error="failedThumbnail = $event.target.getAttribute('src')" />
						<button v-if="document.action_revision" type="button" class="doc-action-marker"
							@click.stop="selectDocument(document, document.action_revision)">
							<i class="fa fa-check-square-o" aria-hidden="true"></i> {{ text.yourActionRequired }}
						</button>
					`, { selectDocument, view_mode }, ["document"]),
					data: () => ({ failedThumbnail: null }),
				},
				sidebar_top: {
					template: `
						<div ref="anchor" class="managed-revision" v-show="!headerTarget || !document.document_file">
							<Teleport :to="headerTarget" :disabled="!headerTarget">
								<div v-if="currentRevision" class="dms-revision-picker" :title="revisionLabel(currentRevision)">
									<span class="dms-revision-full" aria-hidden="true">{{ revisionLabel(currentRevision) }}</span>
									<span class="dms-revision-compact" aria-hidden="true">{{ __("Rev. {0}", [currentRevision.number]) }}</span>
									<i class="fa fa-chevron-down" aria-hidden="true"></i>
									<select id="dms-console-revision" v-model="revision" :aria-label="text.revision" @change="showRevision">
										<option v-for="item in detail.history" :key="item.name" :value="item.name">{{ revisionLabel(item) }}</option>
									</select>
								</div>
							</Teleport>
							<p v-if="!document.document_file" class="text-muted">{{ text.noPreview }}</p>
						</div>
					`,
					setup() {
						const anchor = ref(null);
						const headerTarget = Vue.shallowRef(null);
						Vue.onMounted(() => {
							const sidebar = anchor.value?.closest(".managed-sidebar");
							const header = sidebar?.querySelector(":scope > .sidebar-header");
							const close = header?.querySelector(":scope > .btn-close-sidebar");
							if (!close) return;

							const host = close.ownerDocument.createElement("div");
							host.className = "dms-revision-host";
							close.before(host);
							close.setAttribute("aria-label", text.close);
							headerTarget.value = host;
							const heading = header.querySelector("h4");
							Vue.watchEffect(() => heading?.setAttribute("title", selected_doc.value?.document_name || ""));
						});
						Vue.onUnmounted(() => headerTarget.value?.remove());
						return { __, text, anchor, headerTarget, detail, revision, currentRevision, revisionLabel,
							showRevision, document: selected_doc };
					},
				},
				sidebar_metadata: component(`
					<div v-if="document.company" class="meta-item">
						<div class="meta-icon"><i class="fa fa-building-o"></i></div>
						<div class="meta-content">
							<div class="meta-label">{{ text.company }}</div>
							<div class="meta-value">{{ document.company }}</div>
						</div>
					</div>
				`, { document: selected_doc }),
				sidebar_bottom: component(`
					<div v-if="detail.references.length" class="managed-revision">
						<strong>{{ text.relatedRecords }}</strong>
						<div v-for="reference in detail.references" :key="reference.doctype + ':' + reference.name">
							<a href="#" @click.prevent="openReference(reference)">{{ __(reference.doctype) }}: {{ reference.name }}</a>
						</div>
					</div>
				`, { detail, openReference: ({ doctype, name }) => frappe.set_route("Form", doctype, name) }),
				sidebar_actions: component(`
					<div v-if="workflowActions.length" class="dms-sidebar-workflow">
						<div v-if="workflowActions.length > 2" class="dropup actions-btn-group">
							<button type="button" class="btn btn-default dropdown-toggle"
								data-toggle="dropdown" aria-haspopup="true" aria-expanded="false" :disabled="busy">
								{{ text.workflow }}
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
						<button v-for="action in availableActions" :key="action.key" :data-action="action.key"
							type="button" class="btn btn-default dms-icon-btn" :title="action.label" :aria-label="action.label"
							:disabled="busy" @click="runAction(action.run)">
							<i class="fa" :class="action.icon" aria-hidden="true"></i>
						</button>
						<button type="button" class="btn btn-default dms-icon-btn" data-action="reference"
							:title="text.addReference" :aria-label="text.addReference"
							:disabled="busy" @click="openReferenceDialog">
							<i class="fa fa-link" aria-hidden="true"></i>
						</button>
						<button type="button" class="btn btn-copy-link dms-icon-btn" @click="copyLink"
							:title="text.copyLink" :aria-label="text.copyLink">
							<i class="fa fa-clipboard" aria-hidden="true"></i>
						</button>
						<a v-if="document.original_download" :href="document.original_download" target="_blank"
							class="btn btn-download dms-icon-btn" :title="text.downloadOriginal" :aria-label="text.downloadOriginal">
							<i class="fa fa-download" aria-hidden="true"></i>
						</a>
					</div>
				`, { workflowActions, availableActions, busy, runAction, openReferenceDialog, copyLink, document: selected_doc }),
			},
		};
	}

	frappe.provide("frappe.document_management");
	frappe.document_management.console_adapter = { prepare, setup };
})();
