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
		await Promise.all([
			loadScript("/assets/dinext_dms/js/native_features.js"),
			frappe.require(["/assets/dinext_dms/css/document_console.css", "/assets/dinext_dms/js/target_picker.js"]),
		]);
	}

	function setupSidebarResize(Vue, anchor, viewMode, preferredWidth, label) {
		let dispose;
		Vue.onMounted(() => {
			const panel = anchor.value?.closest(".managed-sidebar");
			const main = panel?.parentElement;
			const list = main?.querySelector(":scope > .paperless-content");
			if (!list) return;

			const owner = panel.ownerDocument;
			const win = owner.defaultView;
			const desktop = win.matchMedia("(width > 992px)");
			const divider = owner.createElement("div");
			divider.className = "dms-sidebar-divider";
			divider.title = label;
			divider.setAttribute("role", "separator");
			divider.setAttribute("aria-label", label);
			divider.setAttribute("aria-orientation", "vertical");
			panel.id ||= "dms-document-sidebar";
			divider.setAttribute("aria-controls", panel.id);
			divider.style.setProperty("--dms-divider-width", win.getComputedStyle(main).columnGap);
			panel.before(divider);

			const listeners = new AbortController();
			const options = { signal: listeners.signal };
			let bounds, width, drag;
			const percent = (value) => String(Math.round(100 * value / bounds.viewport));
			const canResize = () => bounds && bounds.max - bounds.min > 0.5;

			function setWidth(requested, remember = false) {
				const { min, max, span, step, viewport } = bounds;
				width = Math.max(min, Math.min(max, requested));
				if (step) {
					const columns = Math.round((span - width) / step);
					width = span - columns * step;
					main.style.setProperty("--dms-visible-grid-columns", columns);
				} else {
					main.style.removeProperty("--dms-visible-grid-columns");
				}
				main.style.setProperty("--dms-sidebar-width", width + "px");
				divider.setAttribute("aria-valuenow", percent(width));
				if (remember) preferredWidth.value = width / viewport;
			}

			function endDrag() {
				drag = null;
				divider.removeAttribute("data-dms-dragging");
			}

			function measure() {
				if (!desktop.matches) {
					endDrag();
					bounds = null;
					delete main.dataset.dmsSidebarResize;
					return;
				}
				const previous = panel.getBoundingClientRect().width;
				main.dataset.dmsSidebarResize = "";
				const style = win.getComputedStyle(main);
				const margins = win.getComputedStyle(panel);
				const available = main.getBoundingClientRect().width - divider.offsetWidth
					- parseFloat(margins.marginLeft) - parseFloat(margins.marginRight);
				if (available <= 1) return;

				const viewport = win.innerWidth;
				let max = Math.min(viewport * 0.7, available - 1);
				let min = Math.min(viewport * 0.3, max);
				let span = 0;
				let step = 0;
				if (viewMode.value === "grid") {
					const cardSize = parseFloat(style.getPropertyValue("--dms-grid-card-size"));
					const gap = parseFloat(style.getPropertyValue("--dms-grid-gap"));
					const padding = win.getComputedStyle(list);
					const inset = list.offsetWidth - list.clientWidth
						+ parseFloat(padding.paddingLeft) + parseFloat(padding.paddingRight);
					const columnStep = cardSize + gap;
					span = available - inset + gap;
					const fewest = Math.max(1, Math.ceil((span - max) / columnStep));
					const most = Math.floor((span - min) / columnStep);
					if (fewest <= most) {
						step = columnStep;
						min = span - most * step;
						max = span - fewest * step;
					}
				}

				bounds = { viewport, min, max, span, step, direction: style.direction === "rtl" ? 1 : -1 };
				const defaultWidth = step
					? span - parseInt(style.getPropertyValue("--dms-grid-sidebar-columns"), 10) * step
					: previous;
				setWidth(preferredWidth.value === null ? defaultWidth : preferredWidth.value * viewport);
				divider.tabIndex = canResize() ? 0 : -1;
				divider.setAttribute("aria-hidden", String(!canResize()));
				divider.setAttribute("aria-valuemin", percent(min));
				divider.setAttribute("aria-valuemax", percent(max));
			}

			divider.addEventListener("pointerdown", (event) => {
				if (!canResize() || !event.isPrimary || event.button !== 0) return;
				event.preventDefault();
				divider.focus({ preventScroll: true });
				divider.setPointerCapture(event.pointerId);
				drag = { pointer: event.pointerId, x: event.clientX, width };
				divider.dataset.dmsDragging = "";
			}, options);
			divider.addEventListener("pointermove", (event) => {
				if (!bounds || drag?.pointer !== event.pointerId) return;
				setWidth(drag.width + (event.clientX - drag.x) * bounds.direction, true);
			}, options);
			divider.addEventListener("lostpointercapture", endDrag, options);
			divider.addEventListener("keydown", (event) => {
				if (!canResize()) return;
				const change = bounds.direction * (bounds.step || bounds.viewport * 0.02);
				const target = { Home: bounds.min, End: bounds.max, ArrowLeft: width - change,
					ArrowRight: width + change }[event.key];
				if (target === undefined) return;
				event.preventDefault();
				setWidth(target, true);
			}, options);

			const observer = new win.ResizeObserver(measure);
			observer.observe(main);
			win.addEventListener("resize", measure, options);
			const stopWatching = Vue.watch(viewMode, measure, { flush: "post" });
			dispose = () => {
				stopWatching();
				observer.disconnect();
				listeners.abort();
				divider.remove();
				delete main.dataset.dmsSidebarResize;
				main.style.removeProperty("--dms-sidebar-width");
				main.style.removeProperty("--dms-visible-grid-columns");
			};
			measure();
		});
		Vue.onBeforeUnmount(() => dispose?.());
	}

	function setupSearchToolbar(Vue, selectedDoc, isFullscreen) {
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

	function setup({ Vue, documents, categories, tags, selected_doc, loading, filters, view_mode, is_fullscreen,
		sort_by, current_page, total_documents, has_more, page_size, manage_share_links }) {
		const { computed, ref } = Vue;
		const defaultFilters = {
			scope: "effective", company: "", my_approvals: false,
		};
		Object.assign(filters, defaultFilters);
		const settings = ref({ companies: [] });
		const detail = ref(null);
		const revision = ref("");
		const preferredSidebarWidth = ref(null);
		const start = ref(0);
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
		let pendingRevisionSearch = null;
		let openedSearchRevision = null;

		// The native controls start the list request in the same event as the filter update.
		Vue.watch(sharedFilters, ([query], [previousQuery]) => {
			selectDocument(null);
			if (query !== previousQuery) pendingRevisionSearch = query.trim().toLowerCase();
		}, { flush: "sync" });

		function activeFilters() {
			return {
				query: filters.search,
				categories: filters.categories,
				company: filters.company,
				tags: filters.tags,
				scope: filters.scope,
				my_approvals: filters.my_approvals,
				view_mode: view_mode.value,
				sort_by: sort_by.value,
			};
		}

		function sharedFilters() {
			return [filters.search, filters.categories, filters.tags];
		}

		function blockFilters() {
			if (openedSearchRevision) selectDocument(null);
			++listRequest;
			blockedFilterState = JSON.stringify(sharedFilters());
			blocked.value = true;
			loading.value = false;
			documents.value = [];
			start.value = 0;
			current_page.value = 1;
			has_more.value = false;
			total_documents.value = 0;
			listError.value = __("One or more saved filters are unavailable.");
		}

		async function fetchDocuments(offset = 0) {
			if (blocked.value) return;
			const requestId = ++listRequest;
			const selectionAtStart = detailRequest;
			const query = filters.search.trim();
			loading.value = true;
			listError.value = "";
			try {
				const useSemantic = semanticMode.value && semanticAvailable.value && query;
				const args = { filters: JSON.stringify(activeFilters()), start: offset };
				const result = trashMode.value
					? await request("trash", "list_trashed", args)
					: await consoleRequest(useSemantic ? "semantic_documents" : "list_documents", args);
				if (requestId !== listRequest || query !== filters.search.trim()) return;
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
				current_page.value = Math.floor(offset / page_size) + 1;
				has_more.value = result.next != null;
				total_documents.value = !offset && !has_more.value ? documents.value.length : null;
				if (!offset && !trashMode.value && window.location.pathname === documentUrl()) {
					updateSearchSelection(query, selectionAtStart);
				}
			} catch {
				if (requestId !== listRequest) return;
				documents.value = [];
				start.value = 0;
				current_page.value = 1;
				has_more.value = false;
				total_documents.value = 0;
				listError.value = __("Failed to load documents. Please try again.");
			} finally {
				if (requestId === listRequest) loading.value = false;
			}
		}

		function updateSearchSelection(query, selectionAtStart) {
			const match = documents.value.length === 1 ? documents.value[0] : null;
			if (openedSearchRevision && match?.revision !== openedSearchRevision) selectDocument(null);
			if (pendingRevisionSearch && pendingRevisionSearch === query.toLowerCase()
				&& match?.revision.toLowerCase() === pendingRevisionSearch && selectionAtStart === detailRequest) {
				void selectDocument(match);
				openedSearchRevision = match.revision;
			}
		}

		function changeFilters() {
			selectDocument(null);
			blocked.value = false;
			return fetchDocuments();
		}

		function loadFromConsole(resetPage) {
			if (blocked.value && blockedFilterState === JSON.stringify(sharedFilters())) return;
			blocked.value = false;
			return fetchDocuments(resetPage ? 0 : (current_page.value - 1) * page_size);
		}

		const currentRevision = computed(() => detail.value?.history.find(({ name }) => name === revision.value));

		async function showRevision() {
			if (!currentRevision.value) return;
			const chosen = present(currentRevision.value, detail.value);
			const page = Number(new URLSearchParams(window.location.search).get("page"));
			if (Number.isInteger(page) && page > 0) chosen.search_page = page;

			selected_doc.value = chosen;
			setDocumentUrl(chosen.name, chosen.revision, chosen.search_page);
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
				const chosen = revisionName ? result.history.find(({ name }) => name === revisionName)
					: result.effective || result.working || result.history[0];
				if (!chosen) throw new Error("Revision unavailable");
				detail.value = result;
				revision.value = chosen.name;
				await showRevision();
			} catch {
				if (requestId === detailRequest) detailError.value = __("Document is unavailable.");
			}
		}

		function setDocumentUrl(name, revisionName, page) {
			const url = documentUrl(name, revisionName, page);
			if (window.location.pathname + window.location.search !== url) {
				window.history.replaceState(window.history.state, "", url);
			}
		}

		function selectDocument(document, revisionName = document?.revision) {
			pendingRevisionSearch = null;
			openedSearchRevision = null;
			if (trashMode.value && document) return tools.trashActions(document);
			setDocumentUrl(document?.name, revisionName);
			return loadDocument(document?.name, revisionName);
		}

		function selectAssignedRevision(document) {
			const assigned = document.action_revisions;
			const open = (name) => {
				setDocumentUrl(document.name, name);
				return loadDocument(document.name, name);
			};
			if (assigned.length <= 1) return open(document.action_revision);
			frappe.prompt([{
				label: __("Revision"),
				fieldname: "revision",
				fieldtype: "Select",
				reqd: 1,
				options: assigned.map(({ name, revision_number }) => ({
					value: name,
					label: __("Revision {0}", [revision_number]),
				})),
			}], ({ revision: name }) => open(name), __("Choose Assigned Revision"), __("Open"));
		}

		async function afterSave(name, revisionName) {
			if (window.location.pathname !== documentUrl()) return;
			setDocumentUrl(name, revisionName);
			await Promise.all([loadDocument(name, revisionName), fetchDocuments(start.value)]);
		}

		function revisionLabel(item) {
			let label = __("Revision {0}", [item.number]) + " · " + __(item.state);
			if (item.acknowledgment_state) label += " · " + __(item.acknowledgment_state);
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

		const canAddReference = computed(() => Boolean(detail.value?.can_edit_tags));
		function openReferenceDialog() {
			if (canAddReference.value) return runAction(() => addReference(detail.value, afterSave));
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
			sort_by.value = "modified_desc";
			Object.assign(filters, defaultFilters, { search: "", categories: [], tags: [] });
			changeFilters();
		}

		function applyView() {
			const view = selectedView.value;
			if (!view) {
				resetFilters();
				return;
			}
			if (!view.filters) {
				selectDocument(null);
				blockFilters();
				return;
			}
			const values = view.filters;
			Object.assign(filters, {
				search: values.query, categories: values.categories, tags: values.tags,
				scope: values.scope, company: values.company || "", my_approvals: values.my_approvals === true,
			});
			view_mode.value = values.view_mode;
			sort_by.value = values.sort_by || "modified_desc";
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
			pendingRevisionSearch = null;
			openedSearchRevision = null;
			trashMode.value = false;
			const params = new URLSearchParams(window.location.search);
			const name = params.get("document") || params.get("Doc") || params.get("doc");
			const revisionName = params.get("revision") || (name === selected_doc.value?.name ? revision.value : null);
			void loadSettings();
			void fetchViews();
			void fetchDocuments(start.value);
			void loadDocument(name, revisionName);
		}

		function copyLink() {
			const link = window.location.origin + documentUrl(selected_doc.value.name, revision.value, selected_doc.value.search_page);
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
			myApprovals: __("My Tasks"),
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
			resizeSidebar: __("Resize document sidebar"),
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
			sort_disabled: computed(() => trashMode.value || Boolean(semanticMode.value && semanticAvailable.value && filters.search.trim())),
			show_search_help: () => frappe.msgprint({
				title: __("Search documents"),
				message: __("Enter a full revision ID to open that revision.") + " " + __('Use quotes for an exact phrase and a minus sign to exclude a word, for example "work plan" -archive.'),
			}),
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
							...setupSearchToolbar(Vue, selected_doc, is_fullscreen),
							text, settings, tools, trashMode, semanticMode, semanticAvailable,
							toggleSemantic() {
								semanticMode.value = !semanticMode.value;
								return changeFilters();
							},
							toggleTrash() {
								trashMode.value = !trashMode.value;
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

				row_indicator: {
					...component(`
						<img v-if="view_mode === 'grid' && document.thumbnail_url && document.thumbnail_url !== failedThumbnail"
							:key="document.thumbnail_url" :src="document.thumbnail_url" class="dms-grid-thumbnail"
							alt="" loading="lazy" decoding="async" @error="failedThumbnail = $event.target.getAttribute('src')" />
						<button v-if="document.action_revision" type="button" class="doc-action-marker"
							@click.stop="selectAssignedRevision(document)">
							<i class="fa fa-check-square-o" aria-hidden="true"></i> {{ text.yourActionRequired }}
						</button>
					`, { selectAssignedRevision, view_mode }, ["document"]),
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
						setupSidebarResize(Vue, anchor, view_mode, preferredSidebarWidth, text.resizeSidebar);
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
						<button v-if="canAddReference" type="button" class="btn btn-default dms-icon-btn" data-action="reference"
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
				`, { workflowActions, availableActions, busy, runAction, canAddReference, openReferenceDialog, copyLink, document: selected_doc }),
			},
		};
	}

	frappe.provide("frappe.document_management");
	frappe.document_management.console_adapter = { prepare, setup, page_size: 25 };
})();
