(() => {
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

	const previewBundles = new Map();

	function loadPreviewBundle(name) {
		const path = frappe.assets.bundled_asset(name);
		if (!path.startsWith("/assets/")) throw new Error("Preview viewer bundle is unavailable");
		if (!previewBundles.has(path)) {
			previewBundles.set(path, loadScript(path).catch(error => {
				previewBundles.delete(path);
				throw error;
			}));
		}
		return previewBundles.get(path);
	}

	async function prepare() {
		// Desk already loaded the form bundle and its sidebar extensions.
		await Promise.all([
			loadScript("/assets/dinext_dms/js/native_features.js"),
			frappe.require(["/assets/dinext_dms/css/document_console.css", "/assets/dinext_dms/js/target_picker.js",
				"/assets/dinext_dms/js/document_card.js", "/assets/dinext_dms/js/document_layout.js",
				"/assets/dinext_dms/js/file_picker.js", "/assets/dinext_dms/js/document_folders.js"]),
		]);
	}

	function measureFullGrid(main, list) {
		if (!list.clientWidth) return null;
		const win = main.ownerDocument.defaultView;
		const padding = win.getComputedStyle(list);
		const inset = list.offsetWidth - list.clientWidth
			+ parseFloat(padding.paddingLeft) + parseFloat(padding.paddingRight);
		const gap = parseFloat(win.getComputedStyle(main).getPropertyValue("--dms-grid-gap"));
		const available = main.getBoundingClientRect().width - inset;
		const desktop = win.innerWidth >= 1200;
		const minDesktopSize = 220;
		const maxSize = 320;
		let columns = win.innerWidth < 768 ? 2 : 4;
		if (desktop) {
			const standard = Math.floor((available + gap) / (minDesktopSize + gap));
			const ultrawide = Math.floor((available + gap) / (maxSize + gap));
			columns = Math.max(1, Math.min(6, standard), ultrawide);
		}
		const ideal = (available - (columns - 1) * gap) / columns;
		const size = Math.min(maxSize, desktop ? Math.max(minDesktopSize, ideal) : ideal);
		main.style.setProperty("--dms-grid-card-size", size + "px");
		main.style.setProperty("--dms-grid-columns", columns);
		main.toggleAttribute("data-dms-compact-grid", size < minDesktopSize);
		return { size, gap, inset };
	}

	function setupGridSizing(Vue, listFooter, viewMode, selectedDoc) {
		let dispose;
		Vue.onMounted(() => {
			const list = listFooter.value?.parentElement;
			const main = list?.closest(".paperless-main");
			if (!main) return;
			const win = main.ownerDocument.defaultView;
			const update = () => {
				const grid = viewMode.value === "grid";
				main.toggleAttribute("data-dms-grid", grid);
				if (grid) measureFullGrid(main, list);
			};
			const observer = new win.ResizeObserver(update);
			observer.observe(main);
			win.addEventListener("resize", update);
			const stopWatching = Vue.watch([viewMode, () => Boolean(selectedDoc.value)], update, { flush: "post" });
			dispose = () => {
				stopWatching();
				observer.disconnect();
				win.removeEventListener("resize", update);
				main.removeAttribute("data-dms-grid");
				main.removeAttribute("data-dms-compact-grid");
				main.style.removeProperty("--dms-grid-card-size");
				main.style.removeProperty("--dms-grid-columns");
			};
			update();
		});
		Vue.onBeforeUnmount(() => dispose?.());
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
				if (remember) preferredWidth.value = Math.max(0.3, Math.min(0.7, width / viewport));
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
				const grid = viewMode.value === "grid" && measureFullGrid(main, list);
				if (grid) {
					const { size, gap, inset } = grid;
					const columnStep = size + gap;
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

			for (const [selector, label] of [
				[".categories-dropdown-btn", __("Categories")], [".tags-dropdown-btn", __("Tags")],
			]) {
				const filter = toolbar.querySelector(selector);
				if (filter) filter.title = label;
			}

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

	function localizeConsoleDialog() {
		if (frappe.get_route()[0] !== "document-management-console") return;
		const dialog = window.cur_dialog;
		if (dialog?.title === __("Upload New Version")) {
			const note = dialog.get_field("change_log");
			if (note?.df.default === "Uploaded new version" && note.get_value() === note.df.default) {
				const label = __("Uploaded new version");
				if (label !== note.df.default) note.set_value(label);
			}
			return;
		}
		if (dialog?.title !== __("External share links")) return;
		const options = new Map([
			["Original", __("Original")],
			["Searchable PDF", __("Searchable PDF")],
		]);
		const wrapper = dialog.get_field("links_html")?.$wrapper.get(0);
		if (!wrapper) return;

		// The shared dialog renders API values into the list again after create and revoke.
		const translateRows = () => {
			for (const cell of wrapper.querySelectorAll(".share-link-row > span")) {
				const text = cell.firstChild;
				if (text?.nodeType !== Node.TEXT_NODE) continue;
				const value = text.data.split(" · ", 1)[0];
				const translated = options.get(value);
				if (translated && translated !== value) text.data = translated + text.data.slice(value.length);
			}
		};
		const observer = new MutationObserver(translateRows);
		translateRows();
		observer.observe(wrapper, { childList: true });
		dialog.$wrapper.one("hide.bs.modal", () => observer.disconnect());
	}

	async function openChecklistDialog(open) {
		const style = document.body.style;
		const previous = ["overflow-x", "overflow-y"].map(property => ({
			property,
			value: style.getPropertyValue(property),
			priority: style.getPropertyPriority(property),
		}));
		const dialog = await open();
		if (!dialog) return;

		dialog.$wrapper.one("hidden.bs.modal", () => {
			// Frappe writes overflow:auto on close, which can make the Desk body scroll.
			if (style.overflow !== "auto" || document.querySelector(".modal.show")) return;
			for (const { property, value, priority } of previous) {
				style.setProperty(property, value, priority);
			}
		});
		return dialog;
	}

	function setup({ Vue, documents, categories, tags, selected_doc, loading, filters, view_mode, is_fullscreen,
		sort_by, total_documents, manage_share_links,
		open_native_upload, load_text_preview }) {
		const { computed, ref } = Vue;
		const dialogEvent = "frappe.ui.Dialog:shown.dinextDmsConsole";
		Vue.onMounted(() => $(document).on(dialogEvent, localizeConsoleDialog));
		Vue.onUnmounted(() => $(document).off(dialogEvent, localizeConsoleDialog));
		const card = frappe.dinext_dms.documentCard;
		const { request, consoleRequest, cardRequest, failureMessage, unconfirmed,
			documentUrl, present, showDialog, showError, upload } = card;
		const defaultFilters = {
			scope: "effective", processing_errors: false, my_approvals: false, related_records: [], folder_mode: false, folder: "",
		};
		Object.assign(filters, defaultFilters);
		const settings = ref({});
		const detail = ref(null);
		const revision = ref("");
		const cardFields = Vue.shallowRef(null);
		const cardLayout = Vue.shallowRef(null);
		const editSession = Vue.shallowRef(null);
		const savingEdit = ref(false);
		const editFeedback = ref(null);
		const editBlocked = computed(() => ["conflict", "check"].includes(editFeedback.value?.kind));
		let editAttempt;
		const showEditWarning = ref(false);
		const showDraftCreationNotice = ref(false);
		const standalone = Vue.shallowRef(null);
		const activeTab = ref("dms_preview");
		const layoutAPI = frappe.dinext_dms.documentLayout;
		const openingDocument = ref(false);
		let displayedDocument;
		const preferredSidebarWidth = ref(null);
		const listFooter = ref(null);
		const nextOffset = ref(null);
		const nextCursor = ref("");
		const loadingMore = ref(false);
		const moreError = ref("");
		const blocked = ref(false);
		const listError = ref("");
		const detailError = ref("");
		const workflowError = ref("");
		const workflowActionsError = ref(false);
		const workflowActionsLoading = ref(false);
		const workflowComments = ref([]);
		const workflowCommentsError = ref(false);
		const busy = ref(false);
		const trashMode = ref(false);
		const semanticMode = ref(false);
		const semanticAvailable = computed(() => settings.value.semantic_available && filters.scope !== "working" && !filters.processing_errors
			&& !filters.my_approvals && !trashMode.value);
		const tools = frappe.dinext_dms.documentTools({
			request, showDialog, settings: () => settings.value, documents: () => documents.value,
			selectDocument, refresh: () => fetchDocuments(), manageShares: manage_share_links,
		});
		const folders = frappe.dinext_dms.documentFolders.setup(Vue, {
			filters, browse: openFolder, refresh: () => fetchDocuments(), canLeave: canLeaveEditor, card,
		});
		const views = ref([]);
		const viewName = ref("");
		const lastViewCookie = "dinext_dms_view_" + JSON.stringify([
			frappe.session.user, frappe.boot.user?.impersonated_by || null,
		]);
		let firstShow = true;
		let displayedHistoryEntry;
		let showRequest = 0;
		let listRequest = 0;
		let requestedFilters;
		let pageSize;
		let detailRequest;
		Vue.onUnmounted(() => detailRequest?.abort());
		let blockedFilterState;
		let pendingExactSearch = null;
		let openedExactSearch = null;
		let restoringFilters = false;

		// Restore rejected native filter inputs before their handlers can fetch the list.
		Vue.watch(sharedFilters, (current, previous) => {
			if (restoringFilters || JSON.stringify(current) === JSON.stringify(previous)) return;
			const [query] = current;
			if (!canLeaveEditor()) {
				restoringFilters = true;
				[filters.search, filters.categories, filters.tags] = previous;
				restoringFilters = false;
				return;
			}
			++listRequest;
			resetPaging();
			selectDocument(null);
			if (query !== previous[0]) pendingExactSearch = query.trim().toLowerCase();
		}, { flush: "sync" });

		function listFilters() {
			return {
				query: filters.search,
				folder_mode: filters.folder_mode && !trashMode.value,
				folder: filters.folder_mode && !trashMode.value ? filters.folder : "",
				categories: filters.categories,
				tags: filters.tags,
				scope: filters.scope,
				processing_errors: filters.processing_errors,
				my_approvals: filters.my_approvals,
				sort_by: sort_by.value,
				related_records: filters.related_records,
			};
		}

		function activeFilters() {
			return { ...listFilters(), view_mode: view_mode.value };
		}

		function sharedFilters() {
			return [filters.search, filters.categories, filters.tags];
		}

		function resetPaging() {
			nextOffset.value = null;
			loadingMore.value = false;
			moreError.value = "";
			requestedFilters = undefined;
			nextCursor.value = "";
			pageSize = undefined;
		}

		function blockFilters(folderUnavailable = false) {
			if (openedExactSearch || folderUnavailable) selectDocument(null);
			folders.clear();
			folders.unavailable.value = folderUnavailable;
			++listRequest;
			resetPaging();
			blockedFilterState = JSON.stringify(sharedFilters());
			blocked.value = true;
			loading.value = false;
			documents.value = [];
			total_documents.value = 0;
			listError.value = folderUnavailable ? __("This folder is unavailable. Choose a folder to continue.")
				: __("One or more saved filters are unavailable.");
		}

		async function fetchDocuments(offset = 0) {
			const append = offset > 0;
			const criteria = JSON.stringify(listFilters());
			if (blocked.value || (append && (
				loading.value || loadingMore.value || offset !== nextOffset.value || criteria !== requestedFilters
			))) return;
			const requestId = ++listRequest;
			const selectionAtStart = detailRequest;
			const query = filters.search.trim();
			if (append) {
				loadingMore.value = true;
				moreError.value = "";
			} else {
				resetPaging();
				folders.clear();
				requestedFilters = criteria;
				loading.value = true;
				listError.value = "";
				if (listFooter.value?.parentElement) listFooter.value.parentElement.scrollTop = 0;
			}
			try {
				const useSemantic = semanticMode.value && semanticAvailable.value && query;
				const args = { filters: criteria, start: offset };
				if (!trashMode.value) args.cursor = nextCursor.value;
				const result = trashMode.value
					? await request("trash", "list_trashed", args)
					: await consoleRequest(useSemantic ? "semantic_documents" : "list_documents", args);
				if (requestId !== listRequest || criteria !== JSON.stringify(listFilters())) return;
				if (result.unavailable) {
					blockFilters(Boolean(result.folder_unavailable));
					return;
				}

				if (append && !result.reset_paging && pageSize != null && result.page_size !== pageSize) {
					return fetchDocuments();
				}
				const replace = !append || result.reset_paging;
				if (result.reset_paging && listFooter.value?.parentElement) listFooter.value.parentElement.scrollTop = 0;
				pageSize = result.page_size;

				listError.value = result.notice || "";
				if (filters.folder_mode && !trashMode.value) folders.apply(result);
				const items = result.items.map((row) => {
					if (row.is_folder) return { ...row, is_folder: true, document_name: row.title, tags: [] };
					const view = { ...present(row), folder_path: row.folder_path };
					return trashMode.value ? { ...view, original_download: null, can_purge: row.can_purge } : view;
				});
				if (!replace) {
					const seen = new Set(documents.value.map(({ name }) => name));
					for (const item of items) {
						if (seen.has(item.name)) continue;
						seen.add(item.name);
						documents.value.push(item);
					}
				} else {
					documents.value = items;
				}
				nextOffset.value = result.next > (replace ? 0 : offset) ? result.next : null;
				nextCursor.value = result.next_cursor || "";
				total_documents.value = filters.folder_mode && !trashMode.value
					? documents.value.filter(row => !row.is_folder).length : documents.value.length;
				if (replace && !trashMode.value && window.location.pathname === documentUrl()) {
					updateSearchSelection(query, selectionAtStart, result.exact_match);
				}
			} catch {
				if (requestId !== listRequest) return;
				const message = __("Failed to load documents. Please try again.");
				if (append) {
					moreError.value = message;
				} else {
					resetPaging();
					documents.value = [];
					total_documents.value = 0;
					listError.value = message;
				}
			} finally {
				if (requestId === listRequest) {
					if (append) loadingMore.value = false;
					else loading.value = false;
				}
			}
		}

		function loadMore() {
			if (nextOffset.value != null) return fetchDocuments(nextOffset.value);
		}

		function updateSearchSelection(query, selectionAtStart, exactMatch) {
			if (editSession.value) return;
			const match = exactMatch && documents.value.length === 1 ? documents.value[0] : null;
			const key = match ? JSON.stringify([match.name, match.revision]) : null;
			if (openedExactSearch && key !== openedExactSearch) selectDocument(null);
			if (match && pendingExactSearch === query.toLowerCase() && selectionAtStart === detailRequest) {
				void selectDocument(match, match.revision, true);
				openedExactSearch = key;
			}
		}

		function openFolder(name, fromResult = false) {
			if (!canLeaveEditor()) return;
			const navigate = !filters.folder_mode || filters.folder !== name || Boolean(selected_doc.value);
			if (navigate) saveHistoryEntry();
			if (folders.unavailable.value) {
				rememberView("");
				viewName.value = "";
			}
			folders.unavailable.value = false;
			filters.folder_mode = true;
			filters.folder = name;
			if (fromResult && filters.search) {
				restoringFilters = true;
				filters.search = "";
				restoringFilters = false;
			}
			return changeFilters(navigate);
		}

		function toggleFolders() {
			if (!canLeaveEditor()) return;
			if (!filters.folder_mode) return openFolder("");
			saveHistoryEntry();
			folders.unavailable.value = false;
			filters.folder_mode = false;
			filters.folder = "";
			return changeFilters(true);
		}

		function changeFilters(navigate = false) {
			if (folders.unavailable.value) return;
			if (navigate) setDocumentUrl(null, null, null, true);
			selectDocument(null);
			blocked.value = false;
			return fetchDocuments();
		}

		function relatedScope(records) {
			return records.some(({ doctype, exact }) => exact || doctype !== "Company") ? "related" : "effective";
		}

		function applyRelatedRecords(records) {
			filters.related_records = records;
			if (filters.scope !== "working") filters.scope = relatedScope(records);
			return changeFilters();
		}

		const recordLabel = ({ doctype, name }) => __(doctype) + " · " + name;

		function chooseRelatedRecords() {
			if (!canLeaveEditor()) return;
			const picked = [...filters.related_records];
			const fields = frappe.dinext_dms.targetPicker.fields({
				typeName: "target_doctype", typeLabel: __("Reference Type"),
				recordName: "target_name", recordLabel: __("Related Record"),
				purpose: trashMode.value ? "trash_filter" : "filter",
			});
			const dialog = showDialog(__("Related Records"), [
				...fields,
				{ fieldtype: "Button", fieldname: "add_related_record", label: __("Add to filter"), click() {
					if (!addRecord(dialog.get_values())) {
						frappe.msgprint(__("Select a related record."));
						return;
					}
					void dialog.set_value("target_name", "");
					showSelection();
				} },
				{ fieldtype: "HTML", fieldname: "selected_records" },
			], __("Apply Filters"), (values) => {
				addRecord(values);
				if (JSON.stringify(picked) !== JSON.stringify(filters.related_records)) {
					return applyRelatedRecords(picked);
				}
			});
			const selected = dialog.get_field("selected_records").$wrapper.attr("aria-live", "polite");

			function addRecord(values) {
				const { target_doctype: doctype, target_name: name } = values || {};
				if (!doctype || !name) return false;
				if (!picked.some((record) => record.doctype === doctype && record.name === name)) {
					picked.push({ doctype, name });
				}
				return true;
			}

			function showSelection() {
				selected.empty();
				if (!picked.length) return;
				const list = $('<ul class="list-unstyled dms-selected-related-records">').appendTo(selected);
				for (const [index, record] of picked.entries()) {
					const label = recordLabel(record);
					const remove = __("Remove {0} from filter", [label]);
					const button = $('<button type="button" class="btn btn-default btn-xs btn-icon">')
						.attr({ "aria-label": remove, title: remove })
						.append('<i class="fa fa-times" aria-hidden="true"></i>')
						.on("click", () => {
							picked.splice(index, 1);
							showSelection();
						});
					$("<li>").append($("<span>").text(label), button).appendTo(list);
				}
			}

			showSelection();
			dialog.show();
		}

		function clearRelatedRecords() {
			if (canLeaveEditor()) return applyRelatedRecords([]);
		}

		const relatedFilterLabel = computed(() => {
			const records = filters.related_records;
			if (records.length === 1) return recordLabel(records[0]);
			if (records.length > 1) return __("Related records ({0})", [records.length]);
			return __("Related Record");
		});
		const relatedFilterTitle = computed(() => filters.related_records.map(recordLabel).join("\n") || relatedFilterLabel.value);

		function loadFromConsole(resetPage) {
			if (folders.unavailable.value || (blocked.value && blockedFilterState === JSON.stringify(sharedFilters()))) return;
			blocked.value = false;
			if (resetPage && requestedFilters === JSON.stringify(listFilters())) return;
			return fetchDocuments();
		}

		const currentRevision = computed(() => detail.value?.history.find(({ name }) => name === revision.value));

		function startDetailRequest() {
			detailRequest?.abort();
			detailRequest = new AbortController();
			workflowError.value = "";
			workflowActionsError.value = false;
			workflowActionsLoading.value = false;
			workflowComments.value = [];
			workflowCommentsError.value = false;
			return detailRequest;
		}

		function readCard(method, args, selection) {
			return cardRequest("dinext_dms.console." + method, args, { signal: selection?.signal });
		}

		async function loadRevisionActions(item, selection) {
			workflowActionsLoading.value = true;
			workflowActionsError.value = false;
			item.approval_actions = [];
			try {
				const actions = await readCard("get_revision_actions", { document: item.document, revision: item.name }, selection);
				if (selection === detailRequest) item.approval_actions = actions;
			} catch {
				if (selection === detailRequest) workflowActionsError.value = true;
			} finally {
				if (selection === detailRequest) workflowActionsLoading.value = false;
			}
		}

		function retryWorkflowActions() {
			if (currentRevision.value && !workflowActionsLoading.value) {
				void loadRevisionActions(currentRevision.value, detailRequest);
			}
		}

		async function loadRevisionComments(item, selection) {
			if (!item.sealed_at) return;
			try {
				const comments = await cardRequest("dinext_common.workflow_approval.api.get_workflow_comments", {
					doctype: "Dinext Document Revision", name: item.name,
				}, { signal: selection.signal });
				if (selection === detailRequest) workflowComments.value = comments;
			} catch (error) {
				if (selection === detailRequest && ![403, 404].includes(error.status)) {
					workflowCommentsError.value = true;
				}
			}
		}

		function setActiveTab(tab) {
			activeTab.value = tab;
			const sidebar = document.querySelector(".paperless-sidebar.managed-sidebar");
			if (sidebar) sidebar.dataset.dmsTab = tab === "dms_preview" ? "preview" : "metadata";
		}

		async function selectRevision(name, input) {
			if (!canLeaveEditor()) {
				if (input) input.value = revision.value;
				return;
			}
			if (standalone.value) return loadDocument(standalone.value.standalone.name, name);

			const item = detail.value?.history.find(item => item.name === name);
			if (!item) return;
			const selection = startDetailRequest();
			cardFields.value = null;
			detailError.value = "";
			revision.value = name;
			showCard(present(item, { ...detail.value, tags: [] }));
			void loadRevisionActions(item, selection);
			void loadRevisionComments(item, selection);
			try {
				const fields = await readCard("get_revision_fields", { document: item.document, revision: name }, selection);
				if (selection === detailRequest) {
					cardFields.value = fields;
					selected_doc.value.tags = fields.tags || [];
				}
			} catch {
				if (selection === detailRequest) detailError.value = __("Document fields could not be loaded.");
			}
		}

		const versionItems = computed(() => standalone.value
			? standalone.value.versions.map(item => ({ name: item.name, label: __("Version {0}", [item.version_number]) }))
			: (detail.value?.history || []).map(item => ({ name: item.name, label: revisionLabel(item) })));

		function showEdit({ preparedChecklist } = {}) {
			const selected = selected_doc.value;
			if (editSession.value || !selected || !layoutAPI.canInlineEdit(cardFields.value)) return;
			pendingExactSearch = null;
			openedExactSearch = null;
			editSession.value = {
				document: selected.name, revision: selected.revision, payload: cardFields.value,
				workingRevision: detail.value?.working?.name, preparedChecklist,
			};
		}

		async function openChecklistNameDialog() {
			const payload = cardFields.value;
			const checklists = payload?.checklists;
			if (!checklists?.summary.can_add || editSession.value) return;

			const signal = detailRequest.signal;
			const page = $("#page-document-management-console");
			let dialog, preparedChecklist;
			let cancelled = false;
			const isCurrent = () => !cancelled && payload === cardFields.value && !editSession.value;

			function cancel() {
				cancelled = true;
				dialog?.hide();
			}
			function onPageHide(event) {
				if (event.target === event.currentTarget) cancel();
			}

			page.on("hide", onPageHide);
			signal.addEventListener("abort", cancel, { once: true });
			try {
				await layoutAPI.metadata(payload);
				if (!isCurrent()) return;

				const { target, lists } = checklists;
				dialog = await openChecklistDialog(() => window.dinext.checklists.addDialog(
					target, lists.map(list => list.title), result => { preparedChecklist = result; },
				));
				if (!isCurrent()) {
					dialog.hide();
					return;
				}
				if (!dialog.display) return;

				const confirmedChecklist = await new Promise(resolve => {
					dialog.$wrapper.one("hidden.bs.modal", () => resolve(preparedChecklist));
				});
				if (confirmedChecklist && isCurrent()) showEdit({ preparedChecklist: confirmedChecklist });
			} finally {
				dialog?.$wrapper.remove();
				page.off("hide", onPageHide);
				signal.removeEventListener("abort", cancel);
			}
		}

		function addChecklistToEdit() {
			return openChecklistDialog(() => cardLayout.value?.addChecklist());
		}

		function endEdit() {
			editFeedback.value = null;
			editAttempt = null;
			editSession.value = null;
			showEditWarning.value = false;
			showDraftCreationNotice.value = false;
		}

		function canLeaveEditor() {
			if (!editSession.value) return true;
			if (savingEdit.value || cardLayout.value?.hasChanges()) {
				showEditWarning.value = true;
				return false;
			}
			endEdit();
			return true;
		}

		async function verifyEditState(session) {
			try {
				const current = await readCard("open_document", {
					document: session.document, revision: session.revision, sidebar: 1,
				}, detailRequest);
				if (session !== editSession.value) return;
				if (current.card_fields.stamp !== session.payload.stamp || current.working?.name !== session.workingRevision) {
					editFeedback.value = {
						kind: "conflict", revision: current.working?.name || session.revision,
						message: __("The document changed while saving. Reload it to check the result."),
					};
					return;
				}
				editFeedback.value = {
					kind: "retry",
					message: __("The save could not be confirmed. The document is unchanged. You can retry."),
				};
			} catch (error) {
				if (session !== editSession.value) return;
				editFeedback.value = [403, 404].includes(error.status)
					? { kind: "conflict", message: __("Document is unavailable.") }
					: { kind: "check", message: __("The save could not be confirmed. Check the document before trying again.") };
			}
		}

		async function checkEdit() {
			if (!editSession.value || savingEdit.value) return;
			savingEdit.value = true;
			try {
				await verifyEditState(editSession.value);
			} finally {
				savingEdit.value = false;
			}
		}

		function cancelEdit() {
			const session = editSession.value;
			if (!session || savingEdit.value) return;
			const reload = editBlocked.value;
			const target = editFeedback.value?.revision || session.revision;
			endEdit();
			if (reload) void afterSave(session.document, target, true);
		}

		function reloadEditedCard() {
			const session = editSession.value;
			frappe.confirm(__("Reload this document and discard unsaved changes?"), () => {
				if (session === editSession.value) cancelEdit();
			});
		}

		async function saveEdits() {
			const session = editSession.value;
			const layout = cardLayout.value;
			if (!session || !layout || savingEdit.value || editBlocked.value) return;
			editFeedback.value = null;
			const changes = layout.changes();
			if (!changes) return;

			savingEdit.value = true;
			let result;
			try {
				const checklist = await layout.prepareChecklistChanges();
				if (!checklist || layout !== cardLayout.value || session !== editSession.value) return;
				Object.assign(changes, checklist);
				if (!Object.keys(changes).length) return endEdit();
				const payload = JSON.stringify(changes);
				if (editAttempt?.payload !== payload) editAttempt = { payload, id: crypto.randomUUID() };
				result = await cardRequest("dinext_dms.console.edit_document", {
					document: session.document, revision: session.revision, changes: payload,
					expected: session.payload.stamp, operation_id: editAttempt.id,
				}, { write: true });
			} catch (error) {
				if (error.responseJSON?.exc_type === "TimestampMismatchError" || error.status === 409) {
					editFeedback.value = {
						kind: "conflict",
						message: failureMessage(error, __("The document changed. Reopen it before saving.")),
					};
				} else if (unconfirmed(error)) {
					await verifyEditState(session);
				} else {
					editFeedback.value = {
						kind: "error", message: failureMessage(error, __("The document could not be saved. Try again.")),
					};
				}
				return;
			} finally {
				savingEdit.value = false;
			}
			endEdit();
			await afterSave(result.document, result.revision);
		}

		function showCard(document, pinRevision = true) {
			const page = Number(new URLSearchParams(window.location.search).get("page"));
			if (Number.isInteger(page) && page > 0) document.search_page = page;
			selected_doc.value = document;
			setDocumentUrl(document.name, pinRevision ? document.revision : null, document.search_page);
		}

		async function loadDocument(name, revisionName, title, preferRevision = false) {
			const selection = startDetailRequest();
			const previous = selected_doc.value;
			if (displayedDocument !== name) activeTab.value = "dms_preview";
			displayedDocument = name;
			standalone.value = null;
			detail.value = null;
			revision.value = "";
			cardFields.value = null;
			detailError.value = "";
			openingDocument.value = Boolean(name || revisionName);
			selected_doc.value = name ? {
				name, document_name: title || (previous?.name === name && previous.document_name) || __("Document"),
			} : null;
			is_fullscreen.value = false;
			if (!name && !revisionName) return;
			try {
				// Desk form links identify only the revision. Resolve its parent with the user's read permissions.
				if (!name) {
					const source = await cardRequest("frappe.client.get", {
						doctype: "Dinext Document Revision", name: revisionName,
					}, { signal: selection.signal });
					if (selection !== detailRequest) return;
					if (!source?.document) throw new Error("Revision unavailable");
					name = source.document;
					displayedDocument = name;
				}
				const result = await readCard("open_document", {
					document: name, sidebar: 1, ...(revisionName ? { [preferRevision ? "preferred_revision" : "revision"]: revisionName } : {}),
				}, selection);
				if (selection !== detailRequest) return;
				cardFields.value = result.card_fields;
				if (result.standalone) {
					standalone.value = result;
					const document = result.standalone;
					showCard(document, Boolean(revisionName));
					if (/\.(txt|md)$/i.test(document.original_file || "")) {
						void load_text_preview(document.document_download);
					}
					return;
				}
				detail.value = result;
				revision.value = result.selected_revision;
				const item = currentRevision.value;
				if (!item) throw new Error("Revision unavailable");
				showCard(present(item, result), Boolean(revisionName));
				void loadRevisionActions(item, selection);
				void loadRevisionComments(item, selection);
			} catch {
				if (selection !== detailRequest) return;
				selected_doc.value = null;
				detailError.value = __("Document is unavailable.");
			} finally {
				if (selection === detailRequest) openingDocument.value = false;
			}
		}

		function consoleHistoryEntry() {
			const entry = window.history.state?.dinextDmsConsole;
			return entry?.session === lastViewCookie ? entry : null;
		}

		function saveHistoryEntry(path = window.location.href, push = false) {
			const current = consoleHistoryEntry();
			const entry = {
				session: lastViewCookie,
				sequence: current?.sequence ?? frappe.utils.get_random(16),
				position: (current?.position ?? 0) + Number(push),
				view: {
					name: viewName.value,
					filters: JSON.parse(JSON.stringify({
						...activeFilters(),
						sidebar_width: preferredSidebarWidth.value,
					})),
				},
				semantic: semanticMode.value,
			};
			window.history[push ? "pushState" : "replaceState"](
				{ ...window.history.state, dinextDmsConsole: entry }, "", path,
			);
			displayedHistoryEntry = entry;
		}

		function setDocumentUrl(name, revisionName, page, push = false) {
			if (window.location.pathname !== documentUrl()) return;
			const url = new URL(documentUrl(name, revisionName, page), window.location.origin);
			if (!viewName.value) {
				const records = filters.related_records;
				if (records.length === 1) {
					url.searchParams.set("target_doctype", records[0].doctype);
					url.searchParams.set("target_name", records[0].name);
					if (records[0].exact) url.searchParams.set("target_relation", "1");
				} else if (records.length) {
					url.searchParams.set("related_records", JSON.stringify(records));
				}
				if (filters.scope !== "effective" || records.length) url.searchParams.set("scope", filters.scope);
				if (filters.processing_errors) url.searchParams.set("processing_errors", "1");
				if (filters.folder_mode) url.searchParams.set("folder_mode", "1");
				if (filters.folder_mode && filters.folder) url.searchParams.set("folder", filters.folder);
			}
			const path = url.pathname + url.search;
			if (push || window.location.pathname + window.location.search !== path) saveHistoryEntry(path, push);
		}

		function selectDocument(document, revisionName = document?.revision, navigate = false) {
			if (!canLeaveEditor()) return;
			pendingExactSearch = null;
			openedExactSearch = null;
			if (document?.is_folder) return openFolder(document.folder_id, true);
			if (trashMode.value && document) return tools.trashActions(document);
			const name = document?.name;
			let push = false;
			if (navigate) {
				const address = new URLSearchParams(window.location.search);
				const currentName = address.get("document") || address.get("Doc") || address.get("doc");
				push = (name || null) !== currentName || Boolean(revisionName && revisionName !== address.get("revision"));
				if (push) saveHistoryEntry();
			}
			setDocumentUrl(name, revisionName, undefined, push);
			return loadDocument(name, revisionName, document?.document_name);
		}

		function selectAssignedRevision(document) {
			if (!canLeaveEditor()) return;
			const assigned = document.action_revisions;
			const open = name => selectDocument(document, name, true);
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
			}], ({ revision: name }) => open(name), __("Choose Assigned Revision"), __("Open", null, "DMS action"));
		}

		async function afterSave(name, revisionName, preferRevision = false) {
			if (window.location.pathname !== documentUrl()) return;
			setDocumentUrl(name, revisionName, selected_doc.value?.search_page);
			await Promise.all([loadDocument(name, revisionName, undefined, preferRevision), fetchDocuments()]);
		}

		function openReference({ doctype, name }) {
			if (canLeaveEditor()) frappe.set_route("Form", doctype, name);
		}

		const sidebarDetails = computed(() => {
			if (detail.value) return {
				...detail.value,
				tags: cardFields.value?.tags || [],
				can_edit_tags: Boolean(cardFields.value && detail.value.can_edit_tags),
			};
			if (standalone.value && cardFields.value) return card.standaloneDetails(settings.value, cardFields.value);
			return null;
		});
		const relatedRecords = computed(() => card.relatedRecords(sidebarDetails.value));
		const revisionLabel = (item) => card.revisionLabel(item, detail.value);
		const availableActions = computed(() => {
			const actions = standalone.value && sidebarDetails.value
				? card.standaloneActions(settings.value, standalone.value.standalone, cardFields.value, sidebarDetails.value, afterSave)
				: card.documentActions(settings.value, sidebarDetails.value,
					currentRevision.value, afterSave, tools, selected_doc.value?.search_page);
			if (cardFields.value?.checklists?.summary.can_add) {
				const tagsIndex = actions.findIndex(action => action.key === "edit-tags");
				actions.splice(tagsIndex + 1, 0, {
					key: "add-checklist", label: __("Add Checklist"), icon: "fa-plus-square-o",
					run: openChecklistNameDialog,
				});
			}
			if (layoutAPI.canInlineEdit(cardFields.value)) {
				actions.unshift({ key: "edit", label: __("Edit"), icon: "fa-pencil", run: showEdit });
			}
			return actions;
		});
		const edgeKeys = new Set(["external-links", "archive-export", "download", "trash"]);
		const discardActions = computed(() => availableActions.value.filter(action => action.key === "discard"));
		const utilityActions = computed(() => availableActions.value.filter(action => action.key !== "discard" && !edgeKeys.has(action.key)));
		const edgeActions = computed(() => availableActions.value.filter(action => edgeKeys.has(action.key)));
		const workflowActions = computed(() => {
			const item = currentRevision.value;
			let selection = detailRequest;
			const refresh = async () => {
				if (selection !== detailRequest) return;
				const refreshCard = afterSave(item.document, item.name, true);
				selection = detailRequest;
				await refreshCard;
			};
			const report = message => {
				if (selection === detailRequest) workflowError.value = message;
			};
			return card.workflowActions(detail.value, item, refresh, report);
		});
		const workflowForm = {
			get doc() {
				const revision = currentRevision.value;
				const selected = revision || standalone.value?.standalone;
				if (!selected) return null;
				return {
					doctype: revision ? "Dinext Document Revision" : "Document",
					name: selected.name,
					__onload: { dinext_workflow_diagram_available: Boolean(cardFields.value?.workflow_diagram_available) },
				};
			},
		};
		const workflowHelpAvailable = computed(() => frappe.dinext?.workflowDiagramAvailable?.(workflowForm)
			&& Boolean(frappe.dinext.openWorkflowDiagram));
		const workflowHelpIcon = frappe.utils.icon("help", "sm");
		const openWorkflowHelp = () => frappe.dinext.openWorkflowDiagram(workflowForm);

		async function runAction(run) {
			busy.value = true;
			try {
				await run();
			} catch (error) {
				if (!error?.responseJSON) showError();
			} finally {
				busy.value = false;
			}
		}

		async function fetchViews() {
			try {
				views.value = await consoleRequest("list_saved_views");
				return true;
			} catch {
				views.value = [];
				return false;
			}
		}

		const selectedView = computed(() => views.value.find(({ name }) => name === viewName.value));

		function rememberView(name) {
			const key = encodeURIComponent(lastViewCookie).replaceAll("(", "%28").replaceAll(")", "%29");
			const secure = window.location.protocol === "https:" ? "; Secure" : "";
			document.cookie = `${key}=${encodeURIComponent(name)}; Path=${documentUrl()}; Max-Age=${name ? 31536000 : 0}; SameSite=Lax${secure}`;
		}

		function resetFilters() {
			if (!canLeaveEditor()) return;
			viewName.value = "";
			rememberView("");
			preferredSidebarWidth.value = null;
			sort_by.value = "modified_desc";
			folders.clear();
			Object.assign(filters, defaultFilters, { search: "", categories: [], tags: [] });
			changeFilters();
		}

		function setView(view) {
			viewName.value = view.name;
			const values = view.filters;
			preferredSidebarWidth.value = values?.sidebar_width ?? null;
			folders.clear();
			if (!values) {
				if (view.folder_unavailable) Object.assign(filters, { folder_mode: true, folder: "" });
				blockFilters(Boolean(view.folder_unavailable));
				return;
			}
			restoringFilters = true;
			Object.assign(filters, {
				search: values.query, categories: values.categories, tags: values.tags,
				scope: values.scope, processing_errors: values.processing_errors, my_approvals: values.my_approvals,
				related_records: values.related_records,
				folder_mode: Boolean(values.folder_mode), folder: values.folder_mode ? values.folder || "" : "",
			});
			restoringFilters = false;
			view_mode.value = values.view_mode;
			sort_by.value = values.sort_by || "modified_desc";
			blocked.value = false;
		}

		function applyView(event) {
			if (!canLeaveEditor()) {
				event.target.value = viewName.value;
				return;
			}
			const view = views.value.find(({ name }) => name === event.target.value);
			if (!view) return resetFilters();
			setView(view);
			rememberView(view.name);
			selectDocument(null);
			return fetchDocuments();
		}

		function saveView() {
			if (!canLeaveEditor()) return;
			const dialog = showDialog(__("Save current view"), [{
				fieldname: "view_name", fieldtype: "Data", label: __("View name"),
				default: selectedView.value?.view_name, reqd: 1,
			}], __("Submit", null, "Primary action of prompt dialog"), async ({ view_name }) => {
				try {
					const saved = await consoleRequest("save_saved_view", {
						view_name, filters: JSON.stringify({
							...activeFilters(), sidebar_width: preferredSidebarWidth.value,
						}),
					}, "POST");
					viewName.value = saved.name;
					rememberView(saved.name);
					const address = new URLSearchParams(window.location.search);
					if (window.location.pathname === documentUrl()) {
						setDocumentUrl(address.get("document"), address.get("revision"), address.get("page"));
					}
					await fetchViews();
					frappe.show_alert({ message: __("View saved"), indicator: "green" });
				} catch {
					frappe.msgprint(__("The view could not be saved."));
					return false;
				}
			});
			dialog.show();
		}

		function deleteView() {
			if (!canLeaveEditor()) return;
			const view = viewName.value;
			frappe.confirm(__("Delete this saved view?"), async () => {
				try {
					await consoleRequest("delete_saved_view", { view }, "POST");
					if (frappe.get_cookie(lastViewCookie) === view) rememberView("");
					if (viewName.value === view) {
						viewName.value = "";
						if (blocked.value) resetFilters();
					}
					await fetchViews();
				} catch {
					frappe.msgprint(__("The view could not be deleted."));
				}
			});
		}

		function toggleApprovals() {
			if (!canLeaveEditor()) return;
			filters.my_approvals = !filters.my_approvals;
			changeFilters();
		}

		function toggleWorkingRevisions() {
			if (!canLeaveEditor()) return;
			filters.scope = filters.scope === "working" ? relatedScope(filters.related_records) : "working";
			return changeFilters();
		}

		function toggleProcessingErrors() {
			if (!canLeaveEditor()) return;
			filters.processing_errors = !filters.processing_errors;
			return changeFilters();
		}

		function relatedRecordsFromUrl(params) {
			if (params.has("related_records")) {
				try {
					const records = JSON.parse(params.get("related_records"));
					if (Array.isArray(records) && records.every((record) =>
						typeof record?.doctype === "string" && typeof record?.name === "string"
					)) return records;
				} catch {
					// Let the server reject an invalid filter without broadening the results.
				}
				return [{ doctype: "", name: "" }];
			}
			if (!params.has("target_doctype") && !params.has("target_name")) return [];
			const record = { doctype: params.get("target_doctype") || "", name: params.get("target_name") || "" };
			if (params.get("target_relation") === "1") record.exact = true;
			return [record];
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

		async function onShow() {
			const entry = consoleHistoryEntry();
			if (!canLeaveEditor()) {
				if (entry && displayedHistoryEntry?.sequence === entry.sequence) {
					const offset = displayedHistoryEntry.position - entry.position;
					if (offset) window.history.go(offset);
				} else {
					setDocumentUrl(editSession.value.document, editSession.value.revision, selected_doc.value?.search_page);
				}
				return;
			}
			displayedHistoryEntry = entry;
			pendingExactSearch = null;
			openedExactSearch = null;
			trashMode.value = false;
			const params = new URLSearchParams(window.location.search);
			const name = params.get("document") || params.get("Doc") || params.get("doc");
			const revisionName = params.get("revision");
			const records = relatedRecordsFromUrl(params);
			const filterLink = records.length || ["scope", "processing_errors", "query", "folder_mode", "folder"].some((key) => params.has(key));
			const restoreHistory = entry && (
				!firstShow || performance.getEntriesByType("navigation")[0]?.type === "back_forward"
			);
			if (restoreHistory) {
				setView(entry.view);
				semanticMode.value = entry.semantic;
			} else if (filterLink) {
				const scope = params.get("scope") || relatedScope(records);
				viewName.value = "";
				restoringFilters = true;
				Object.assign(filters, defaultFilters, {
					search: params.get("query") || "", categories: [], tags: [],
					related_records: records,
					folder_mode: params.get("folder_mode") === "1" || params.has("folder"), folder: params.get("folder") || "",
					scope: ["archive", "processing_errors"].includes(scope) ? "effective" : scope,
					processing_errors: params.get("processing_errors") === "1" || scope === "processing_errors",
				});
				restoringFilters = false;
				sort_by.value = "modified_desc";
				blocked.value = false;
			}
			const show = ++showRequest;
			const configured = loadSettings();
			const loadedViews = fetchViews();
			if (firstShow && !restoreHistory && !filterLink && !params.has("create")) {
				const remembered = frappe.get_cookie(lastViewCookie);
				if (remembered) {
					const listVersion = listRequest;
					loading.value = true;
					const loaded = await loadedViews;
					if (show !== showRequest || window.location.pathname !== documentUrl()) return;
					firstShow = false;
					if (listVersion !== listRequest) return;
					if (loaded) {
						const view = views.value.find(({ name }) => name === remembered);
						if (view) setView(view);
						else rememberView("");
					}
				}
			}
			firstShow = false;
			void fetchDocuments();
			if (!folders.unavailable.value) void loadDocument(name, revisionName);
			if (params.has("create")) {
				setDocumentUrl();
				void configured.then(() => {
					if (params.get("create") === "native" || !settings.value.can_create) open_native_upload();
					else upload(settings.value, afterSave, null, filters.folder_mode ? filters.folder : "");
				});
			}
		}

		const OriginalPreview = {
			props: ["file", "filename"],
			template: `
				<div class="doc-preview dms-original-preview" :aria-busy="loading">
					<p v-if="!file || failed" class="text-muted dms-no-preview" role="status">{{ __("Preview not available") }}</p>
					<p v-else-if="loading" class="text-preview-loading" role="status">{{ __("Loading text...") }}</p>
					<pre v-else-if="file.format === 'txt'" class="text-preview-pre" tabindex="0"><code>{{ text }}</code></pre>
					<img v-else :src="file.url" :alt="filename" @error="failed = true" />
				</div>
			`,
			setup(props) {
				const loading = ref(props.file?.format === "txt");
				const text = ref("");
				const failed = ref(false);
				const request = new AbortController();
				Vue.onBeforeUnmount(() => request.abort());
				Vue.onMounted(async () => {
					if (!loading.value) return;
					try {
						const response = await fetch(props.file.url, {
							signal: request.signal, mode: "same-origin", redirect: "error",
						});
						if (!response.ok || !response.headers.get("content-type")?.startsWith("text/plain")) {
							throw new Error("Text preview unavailable");
						}
						const content = await response.text();
						if (!request.signal.aborted) text.value = content;
					} catch {
						if (!request.signal.aborted) failed.value = true;
					} finally {
						if (!request.signal.aborted) loading.value = false;
					}
				});
				return { __, loading, text, failed };
			},
		};

		const InteractivePreview = {
			props: ["file", "filename"],
			template: `
				<div class="doc-preview dms-interactive-preview" :aria-busy="loading">
					<div ref="frame" class="dms-viewer-frame"></div>
					<p v-if="loading || failed" class="text-muted dms-no-preview dms-viewer-status" role="status">
						{{ failed ? __("Interactive preview is unavailable.") : __("Loading preview...") }}
					</p>
					<button v-if="!loading && !failed" type="button" class="fullscreen-btn" data-action="expand-preview"
						:title="__('Expand preview')" :aria-label="__('Expand preview')" @click="expand">
						<i class="fa fa-expand" aria-hidden="true"></i>
					</button>
				</div>
			`,
			setup(props) {
				const frame = ref(null);
				const loading = ref(true);
				const failed = ref(false);
				let request, host, dialog, dispose, page;

				function release() {
					request?.abort();
					request = null;
					dialog?.hide();
					dispose?.();
					dispose = null;
					host?.remove();
					host = null;
				}

				function onPageHide(event) {
					if (event.target === event.currentTarget) release();
				}

				function onPageShow(event) {
					// Give the console's route handler a chance to replace the card first.
					if (event.target === event.currentTarget) void Vue.nextTick(load);
				}

				async function load() {
					if (request || !frame.value?.isConnected || !page.is(":visible")) return;
					request = new AbortController();
					const { signal } = request;
					const container = document.createElement("div");
					container.className = "dms-viewer-surface";
					host = container;
					frame.value.append(container);
					loading.value = true;
					failed.value = false;
					try {
						const [response] = await Promise.all([
							fetch(props.file.url, { signal, mode: "same-origin", redirect: "error" }),
							loadPreviewBundle(props.file.bundle),
						]);
						if (!response.ok) throw new Error("Preview unavailable");
						const blob = await response.blob();
						if (signal.aborted) return;
						const viewer = frappe.document_management.preview_viewers?.[props.file.viewer];
						if (typeof viewer !== "function") throw new Error("Preview viewer did not register");
						const cleanup = await viewer({ container, file: blob, filename: props.filename, signal });
						if (signal.aborted) cleanup?.();
						else dispose = cleanup;
					} catch {
						if (!signal.aborted) failed.value = true;
					} finally {
						if (!signal.aborted) loading.value = false;
					}
				}

				Vue.onMounted(() => {
					// Desk keeps the Vue app mounted when it hides this page.
					page = $(frame.value).closest(".page-container");
					page.on("hide", onPageHide).on("show", onPageShow);
					void load();
				});

				function expand() {
					if (dialog || !request) return;
					dialog = new frappe.ui.Dialog({
						title: frappe.utils.escape_html(props.filename),
						size: "extra-large",
						// Bootstrap ignores hide() during the opening animation.
						animate: false,
						fields: [{ fieldname: "preview", fieldtype: "HTML" }],
						onhide() {
							if (request) frame.value.append(host);
							const wrapper = dialog.$wrapper;
							dialog = null;
							wrapper.one("hidden.bs.modal", () => wrapper.remove());
						},
					});
					dialog.$wrapper.attr("aria-busy", "false");
					const target = dialog.fields_dict.preview.$wrapper[0];
					dialog.$wrapper.one("shown.bs.modal", () => target.append(host));
					dialog.show();
				}

				Vue.onBeforeUnmount(() => {
					page?.off("hide", onPageHide).off("show", onPageShow);
					release();
				});
				return { __, frame, loading, failed, expand };
			},
		};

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
			workflow: __("Workflow"),
			workingRevisions: __("Working Revisions"),
			processingErrors: __("Processing Errors"),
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
			tags: __("Tags"),
			relatedRecord: __("Related Record"),
			clearRelatedFilter: __("Clear related record filter"),
			primaryContext: __("Primary Context"),
			evidence: __("Evidence"),
			copyLink: __("Copy Link"),
			downloadOriginal: __("Download Original File"),
		};
		const component = (template, bindings, props) => ({
			template,
			props,
			setup: () => ({ __, text, ...bindings }),
		});

		return {
			share_methods: card.shareMethods,
			pick_files: (options) => frappe.dinext_dms.pickFiles({
				...options, restrictions: settings.value.upload_limits.native,
			}),
			load_documents: loadFromConsole,
			sort_disabled: computed(() => trashMode.value || Boolean(semanticMode.value && semanticAvailable.value && filters.search.trim())),
			show_search_help: () => frappe.msgprint({
				title: __("Search documents"),
				message: __("Enter a full document or revision ID to open it. Use id: for exact lookup.") + " " + __('Use quotes for an exact phrase and a minus sign to exclude a word, for example "work plan" -archive.'),
			}),
			select_document: document => selectDocument(document, document?.revision, true),
			on_show: onShow,
			hide_empty_state: computed(() => !!listError.value),
			sidebar_class: "managed-sidebar",
			components: {
				status_filter: component(`
					<div class="filter-box dms-related-filter">
						<button type="button" class="btn-refresh" data-dms-related-filter
							:title="relatedFilterTitle" :aria-label="text.relatedRecord"
							:class="{active: filters.related_records.length}" :aria-pressed="Boolean(filters.related_records.length)"
							@click="chooseRelatedRecords">
							<i class="fa fa-link" aria-hidden="true"></i> <span>{{ relatedFilterLabel }}</span>
						</button>
						<button v-if="filters.related_records.length" type="button" class="btn-refresh"
							:title="text.clearRelatedFilter" :aria-label="text.clearRelatedFilter" @click="clearRelatedRecords">
							<i class="fa fa-times" aria-hidden="true"></i>
						</button>
					</div>
				`, { filters, relatedFilterLabel, relatedFilterTitle, chooseRelatedRecords, clearRelatedRecords }),
				filter_dropdown_actions: {
					props: ["filterKind", "item", "close"],
					template: `
						<button v-if="item?.can_edit" type="button" class="btn btn-default btn-xs btn-icon dms-filter-edit"
							:data-dms-filter-edit="filterKind" :aria-label="editLabel" :title="editLabel" @click.stop="open">
							<i class="fa fa-pencil" aria-hidden="true"></i>
						</button>
						<button v-else-if="!item && canCreate" type="button" class="dropdown-item dms-filter-create"
							:data-dms-filter-create="filterKind" @click.stop="open">
							<i class="fa fa-plus" aria-hidden="true"></i> {{ createLabel }}
						</button>
					`,
					setup(props) {
						const category = props.filterKind === "category";
						const doctype = category ? "Document Category" : "Document Tag";
						const canCreate = computed(() => category
							? settings.value.can_create_categories : settings.value.can_create_tags);
						const createLabel = category ? __("New Category") : __("New Tag");
						const editLabel = computed(() => __("Edit {0}", [props.item?.name]));
						function open() {
							if (!canLeaveEditor()) return;
							props.close();
							if (props.item) return frappe.set_route("Form", doctype, props.item.name);
							return frappe.model.with_doctype(doctype, () => {
								const name = frappe.model.make_new_doc_and_get_name(doctype, true);
								return frappe.set_route("Form", doctype, name);
							});
						}
						return { canCreate, createLabel, editLabel, open };
					},
				},
				saved_views: component(`
					<template v-if="settings.can_save_view">
						<button type="button" class="btn-refresh dms-toolbar-icon" data-dms-my-tasks :class="{active: filters.my_approvals}"
							:aria-pressed="filters.my_approvals" :aria-label="text.myApprovals" :title="text.myApprovals" @click="toggleApprovals">
							<i class="fa fa-check-square-o" aria-hidden="true"></i>
						</button>
						<button type="button" class="btn-refresh dms-toolbar-icon" data-dms-revision-filter="working"
							:class="{active: filters.scope === 'working'}" :aria-pressed="filters.scope === 'working'"
							:aria-label="text.workingRevisions" :title="text.workingRevisions" @click="toggleWorkingRevisions">
							<i class="fa fa-code-fork" aria-hidden="true"></i>
						</button>
						<button type="button" class="btn-refresh dms-toolbar-icon" data-dms-revision-filter="errors"
							:class="{active: filters.processing_errors}" :aria-pressed="filters.processing_errors"
							:aria-label="text.processingErrors" :title="text.processingErrors" @click="toggleProcessingErrors">
							<i class="fa fa-exclamation-triangle" aria-hidden="true"></i>
						</button>
						<div class="filter-box saved-view-box">
							<select :value="viewName" @change="applyView" :aria-label="text.savedViews">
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
				`, { settings, filters, views, viewName, blocked, applyView, saveView, deleteView, toggleApprovals,
					toggleWorkingRevisions, toggleProcessingErrors,
				}),
				toolbar_actions: {
					template: `
						<button v-if="settings.can_save_view && !trashMode" type="button" class="btn-refresh dms-toolbar-icon dms-folder-toggle"
							data-dms-folder-toggle :class="{active: filters.folder_mode}" :aria-pressed="filters.folder_mode"
							:aria-label="__('Folders')" :title="__('Folders')" @click="toggleFolders">
							<i class="fa fa-folder-o" aria-hidden="true"></i>
						</button>
						<span ref="anchor" hidden></span>
						<Teleport v-if="target" :to="target">
							<button v-if="settings.can_save_view && !trashMode" type="button" class="btn-refresh"
								data-dms-tool="semantic" :class="{active: semanticMode && semanticAvailable}"
								:aria-label="text.semantic" :aria-pressed="semanticMode && semanticAvailable" :title="text.semantic"
								:disabled="!semanticAvailable" @click="toggleSemantic">
								<i class="fa fa-search-plus" aria-hidden="true"></i>
							</button>
							<button v-if="settings.chat_available && !trashMode" type="button"
								class="btn-refresh dms-chat-launch" data-dms-tool="chat"
								:aria-label="text.chat" :title="text.chat" :disabled="busy" @click="openChat">
								<i class="fa fa-comment-o" aria-hidden="true"></i>
							</button>
							<button v-if="smallScreen" ref="button" type="button" class="btn-refresh dms-search-toggle"
								:aria-label="label" :title="label" :aria-expanded="expanded" :aria-controls="controlsId"
								@click="toggleSearch">
								<i class="fa" :class="expanded ? 'fa-chevron-up' : 'fa-chevron-down'"
									aria-hidden="true"></i>
							</button>
						</Teleport>
						<div v-if="settings.can_save_view" class="dropdown">
							<button type="button" class="btn-refresh dropdown-toggle" data-toggle="dropdown"
								:aria-label="text.documentTools" :title="text.documentTools" aria-haspopup="true">
								<i class="fa fa-ellipsis-h" aria-hidden="true"></i>
							</button>
							<div class="dropdown-menu">
								<button v-if="!trashMode" type="button" class="dropdown-item" data-dms-tool="export" @click="tools.chooseExport">{{ text.exportZip }}</button>
								<button v-if="!trashMode && settings.can_create" type="button" class="dropdown-item"
									data-dms-tool="import" @click="importZip">{{ text.importZip }}</button>
								<button v-if="settings.can_create" type="button" class="dropdown-item" data-dms-tool="trash"
									@click="toggleTrash">{{ trashMode ? text.leaveTrash : text.trash }}</button>
							</div>
						</div>
						<button v-if="settings.can_create && !trashMode" class="btn-upload" :disabled="folderUnavailable" @click="newDocument">
							<i class="fa fa-cloud-upload"></i> {{ text.newDocument }}
						</button>
						<button v-if="filters.folder_mode && !trashMode && canCreateFolder" type="button" class="btn-refresh dms-new-folder"
							data-dms-new-folder @click="createFolder"><i class="fa fa-folder-o" aria-hidden="true"></i> {{ __('New Folder') }}</button>
					`,
					setup() {
						return {
							...setupSearchToolbar(Vue, selected_doc, is_fullscreen),
							__, text, settings, tools, trashMode, busy, filters, toggleFolders, semanticMode, semanticAvailable,
							canCreateFolder: folders.canCreate, createFolder: folders.create, folderUnavailable: folders.unavailable,
							toggleTrash() {
								if (!canLeaveEditor()) return;
								trashMode.value = !trashMode.value;
								return changeFilters();
							},
							toggleSemantic() {
								if (!canLeaveEditor()) return;
								semanticMode.value = !semanticMode.value;
								return changeFilters();
							},
							openChat: () => canLeaveEditor() && runAction(() => tools.openChat(null, null, activeFilters())),
							newDocument: () => canLeaveEditor() && upload(settings.value, afterSave, null, filters.folder_mode ? filters.folder : ""),
							importZip: () => canLeaveEditor() && tools.importZip(),
						};
					},
				},
				list_status: { ...component(`
					<FolderNavigation v-if="!trashMode" />
					<div v-if="listError" class="alert alert-warning" role="status">
						{{ listError }}
						<button v-if="blocked && !folderUnavailable" class="btn btn-default btn-sm" @click="resetFilters">{{ text.resetFilters }}</button>
					</div>
					<div v-if="detailError" class="alert alert-warning" role="status">{{ detailError }}</div>
				`, { listError, detailError, blocked, resetFilters, trashMode, folderUnavailable: folders.unavailable }),
					components: { FolderNavigation: folders.navigation },
				},

				list_footer: {
					template: `
						<div ref="listFooter" v-show="nextOffset != null" class="paperless-pagination">
							<span v-if="moreError" class="text-danger" role="status">{{ moreError }}</span>
							<button type="button" class="btn btn-sm btn-default" data-dms-load-more
								:aria-disabled="loadingMore" :aria-busy="loadingMore" @click="loadMore">
								<i v-if="loadingMore" class="fa fa-spinner fa-spin" aria-hidden="true"></i>
								{{ loadingMore ? __("Loading...") : __("Load More") }}
							</button>
						</div>
					`,
					setup() {
						setupGridSizing(Vue, listFooter, view_mode, selected_doc);
						Vue.watch([listFooter, nextOffset, nextCursor], ([footer, offset, cursor], previous, onCleanup) => {
							if (!footer || offset == null || !window.IntersectionObserver) return;
							const observer = new IntersectionObserver((entries) => {
								if (entries.at(-1)?.isIntersecting && offset === nextOffset.value
									&& cursor === nextCursor.value && !moreError.value) {
									void loadMore();
								}
							}, { root: footer.parentElement, rootMargin: "0px 0px 600px" });
							observer.observe(footer);
							onCleanup(() => observer.disconnect());
						}, { flush: "post" });
						return { __, listFooter, nextOffset, loadingMore, moreError, loadMore };
					},
				},

				row_indicator: {
					components: { FolderItem: folders.item },
					...component(`
						<FolderItem v-if="document.is_folder" :row="document" />
						<small v-else-if="document.folder_path" class="dms-folder-path">{{ document.folder_path }}</small>
						<small v-if="view_mode === 'grid' && filters.search.trim() && document.category"
							class="text-muted" data-dms-result-category>{{ document.category }}</small>
						<img v-if="view_mode === 'grid' && document.thumbnail_url && document.thumbnail_url !== failedThumbnail"
							:key="document.thumbnail_url" :src="document.thumbnail_url" class="dms-grid-thumbnail"
							alt="" loading="lazy" decoding="async" @error="failedThumbnail = $event.target.getAttribute('src')" />
						<button v-if="document.action_revision" type="button" class="doc-action-marker"
							@click.stop="selectAssignedRevision(document)">
							<i class="fa fa-check-square-o" aria-hidden="true"></i> {{ text.yourActionRequired }}
						</button>
					`, { filters, selectAssignedRevision, view_mode }, ["document"]),
					data: () => ({ failedThumbnail: null }),
				},
				sidebar_top: {
					components: { OriginalPreview, InteractivePreview },
					template: `
						<div ref="anchor" class="managed-revision" v-show="!headerTarget || !document.document_file">
							<Teleport :to="headerTarget" :disabled="!headerTarget">
								<div v-if="currentRevision" class="dms-revision-picker" :title="revisionLabel(currentRevision)">
									<span class="dms-revision-full" aria-hidden="true">{{ revisionLabel(currentRevision) }}</span>
									<span class="dms-revision-compact" aria-hidden="true">{{ __("Rev. {0}", [currentRevision.number]) }}</span>
									<i class="fa fa-chevron-down" aria-hidden="true"></i>
									<select id="dms-console-revision" :value="revision" :aria-label="text.revision"
										@change="selectRevision($event.target.value, $event.target)">
										<option v-for="item in detail.history" :key="item.name" :value="item.name">{{ revisionLabel(item) }}</option>
									</select>
								</div>
							</Teleport>
						</div>
						<section v-if="workflowComments.length" data-dms-workflow-comments
							class="alert alert-warning dms-workflow-comments" :aria-label="__('Approval comments')">
							<h6>{{ __("Approval comments") }}</h6>
							<div v-for="row in workflowComments" :key="row.task_name">
								<strong>{{ row.author_name || row.author }}</strong>
								<p>{{ row.comment }}</p>
							</div>
						</section>
						<p v-else-if="workflowCommentsError" class="alert alert-warning dms-workflow-comments" role="status">
							{{ __("Approval comments could not be loaded.") }}
						</p>
						<div ref="fieldsHost" class="dms-card-layout" :inert="savingEdit" :aria-busy="savingEdit"></div>
						<Teleport v-if="detailsHost && sidebarDetails" :to="detailsHost">
							<div class="dms-sidebar-details">
								<section class="dms-sidebar-relations">
									<h6>{{ text.relatedRecords }}</h6>
									<div v-for="record in relatedRecords" :key="record.id || record.doctype + ':' + record.name" class="dms-related-row">
										<a href="#" @click.prevent="openReference(record)">{{ __(record.doctype) }}: {{ record.name }}</a>
										<small v-if="record.relation === 'Primary Context'" class="text-muted">{{ text.primaryContext }}</small>
										<small v-if="record.relation === 'Evidence'" class="text-muted">{{ text.evidence }}</small>
									</div>
									<span v-if="!relatedRecords.length" class="text-muted">—</span>
								</section>
								<section class="dms-sidebar-tags">
									<h6>{{ text.tags }}</h6>
									<div v-if="sidebarDetails.tags.length" class="dms-sidebar-tag-list">
										<span v-for="tag in sidebarDetails.tags" :key="tag.name" class="keyword-badge"
											:class="{ 'tag-colored': tag.color }" :style="tag.color ? { '--tag-color': tag.color } : null">
											{{ tag.name }}
										</span>
									</div>
									<span v-else class="text-muted">—</span>
								</section>
							</div>
						</Teleport>
						<p v-if="openingDocument" class="text-muted dms-no-preview" role="status" data-dms-opening>
							<i class="fa fa-spinner fa-spin" aria-hidden="true"></i> {{ __("Loading...") }}
						</p>
						<template v-else-if="activeTab === 'dms_preview' && !document.document_file">
							<InteractivePreview v-if="currentRevision?.inline_preview?.viewer" :key="currentRevision.name"
								:file="currentRevision.inline_preview" :filename="currentRevision.filename" />
							<p v-else-if="currentRevision?.prepares_preview" class="text-muted dms-no-preview" role="status"
								:data-preview-status="currentRevision.preview_status">{{ currentRevision.preview_status === "Failed"
									? __("The PDF preview could not be prepared.") : __("Preparing PDF preview...") }}</p>
							<OriginalPreview v-else-if="currentRevision?.filename" :key="currentRevision.name"
								:file="currentRevision.inline_preview" :filename="currentRevision.filename" />
							<p v-else class="text-muted dms-no-preview">{{ text.noPreview }}</p>
						</template>
					`,
					setup() {
						const anchor = ref(null);
						const fieldsHost = ref(null);
						const detailsHost = Vue.shallowRef(null);
						const headerTarget = Vue.shallowRef(null);
						let mounted;
						let building = 0;

						function destroyLayout() {
							detailsHost.value = null;
							if (cardLayout.value === mounted) cardLayout.value = null;
							mounted?.destroy();
							mounted = null;
						}

						Vue.watch([fieldsHost, () => editSession.value?.payload || cardFields.value, editSession], async ([host, payload, session]) => {
							const current = ++building;
							destroyLayout();
							if (!host || !payload) return;
							try {
								const meta = await layoutAPI.metadata(payload);
								if (current !== building) return;
								const revisionFields = session?.payload.new_revision_fields;
								const onChanges = revisionFields?.length ? changes => {
									if (editSession.value !== session) return;
									showDraftCreationNotice.value = revisionFields.some(key => {
										if (!Object.hasOwn(changes, key)) return false;
										if (key === "title" || key === "document_code") {
											// Saving trims the title and document number before deciding on a new revision.
											return (changes[key] || "").trim() !== (payload.values[key] || "");
										}
										return true;
									});
								} : undefined;
								mounted = layoutAPI.mount(host, meta, payload, {
									editing: Boolean(session), withPreview: true, active: activeTab.value, onTab: setActiveTab,
									preparedChecklist: session?.preparedChecklist,
									versions: versionItems.value, openVersion: selectRevision, onChanges,
								});
								cardLayout.value = mounted;
								detailsHost.value = mounted.detailsHost;
							} catch {
								if (current === building) detailError.value = __("Document fields could not be loaded.");
							}
						}, { flush: "post" });
						Vue.onUnmounted(() => {
							building++;
							destroyLayout();
						});
						setupSidebarResize(Vue, anchor, view_mode, preferredSidebarWidth, text.resizeSidebar);
						Vue.onMounted(() => {
							const sidebar = anchor.value?.closest(".managed-sidebar");
							if (sidebar) Vue.watchEffect(() => { sidebar.dataset.dmsEditing = String(Boolean(editSession.value)); });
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
						return { __, text, anchor, fieldsHost, detailsHost, headerTarget, detail, revision, currentRevision, revisionLabel,
							sidebarDetails, relatedRecords, openReference,
							workflowComments, workflowCommentsError,
							selectRevision, activeTab, openingDocument, savingEdit, document: selected_doc };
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
				sidebar_actions: component(`
					<div v-if="editSession" class="dms-sidebar-utilities dms-inline-edit-actions">
						<span v-if="showDraftCreationNotice" class="dms-inline-edit-notice dms-new-revision-notice" role="status">
							{{ __("Saving these changes will create a new draft revision.") }}
						</span>
						<span v-if="showEditWarning" class="dms-inline-edit-notice" role="status">{{ __("Save or cancel your changes.") }}</span>
						<div v-if="editFeedback" data-dms-edit-feedback class="alert dms-card-feedback"
							:class="editFeedback.kind === 'retry' ? 'alert-warning' : 'alert-danger'" role="alert">
							{{ editFeedback.message }}
							<button v-if="editFeedback.kind === 'conflict'" type="button" class="btn btn-default btn-sm"
								data-action="reload-edit" :disabled="savingEdit" @click="reloadEditedCard">
								{{ __("Reload document") }}
							</button>
							<button v-else-if="editFeedback.kind === 'check'" type="button" class="btn btn-default btn-sm"
								data-action="check-edit" :disabled="savingEdit" @click="checkEdit">
								{{ __("Check document status") }}
							</button>
						</div>
						<button v-if="editSession.payload.checklists?.summary.can_add" type="button"
							class="btn btn-default dms-icon-btn" data-action="add-checklist"
							:title="__('Add Checklist')" :aria-label="__('Add Checklist')"
							:disabled="savingEdit || editBlocked || !cardLayout" @click="addChecklistToEdit()">
							<i class="fa fa-plus-square-o" aria-hidden="true"></i>
						</button>
						<button type="button" class="btn btn-default" data-action="cancel-edit"
							:disabled="savingEdit" @click="cancelEdit">{{ __("Cancel") }}</button>
						<button type="button" class="btn btn-primary" data-action="save-edit"
							:disabled="savingEdit || editBlocked || !cardLayout" @click="saveEdits">{{ __("Save") }}</button>
					</div>
					<template v-else>${card.actionTemplate}</template>
				`, { editSession, savingEdit, showEditWarning, showDraftCreationNotice, cardLayout, addChecklistToEdit, saveEdits, cancelEdit,
					currentRevision, discardActions, workflowActions, utilityActions, edgeActions, busy, runAction,
					editFeedback, editBlocked, reloadEditedCard, checkEdit, workflowError, workflowActionsError,
					retryWorkflowActions, workflowHelpAvailable, workflowHelpIcon, openWorkflowHelp }),
			},
		};
	}

	// Desk evaluates this page script before inserting the page stylesheet.
	// Scope the legacy provider's placeholder to its own console on Frappe v15.
	const consolePage = window.locals?.Page?.["document-management-console"];
	if (consolePage?.style) {
		consolePage.style = consolePage.style.replace(/^\.skeleton-card(?=\s*\{)/m, ".paperless-app .skeleton-card");
	}

	frappe.provide("frappe.document_management");
	frappe.document_management.console_adapter = { prepare, setup, page_size: 25 };
})();
