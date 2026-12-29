(() => {
	function setup(Vue, { filters, browse, refresh, canLeave, card }) {
		const { ref, shallowRef, computed, nextTick, watch } = Vue;
		const { folderField, folderQuery } = card;
		const breadcrumbs = ref([]);
		const canCreate = ref(false);
		const canMoveToRoot = ref(false);
		const unavailable = ref(false);
		const context = shallowRef(null);
		const menu = ref(null);

		function clear() {
			context.value = null;
			breadcrumbs.value = [];
			canCreate.value = false;
			canMoveToRoot.value = false;
			unavailable.value = false;
		}

		function apply(result) {
			breadcrumbs.value = result.breadcrumbs || [];
			canCreate.value = Boolean(result.can_create_folder);
			canMoveToRoot.value = Boolean(result.can_move_to_root);
		}

		function close(restoreFocus = false) {
			const trigger = context.value?.trigger;
			context.value = null;
			if (restoreFocus && trigger?.isConnected) trigger.focus({ preventScroll: true });
		}

		function openMenu(row, event, trigger) {
			event.preventDefault();
			event.stopPropagation();
			if (!canLeave()) return;
			const pointer = event.type === "contextmenu" && (event.clientX || event.clientY);
			const anchor = pointer ? event.currentTarget : trigger;
			const box = anchor.getBoundingClientRect();
			const offset = pointer ? { x: event.clientX - box.left, y: event.clientY - box.top } : null;
			context.value = { row, trigger, anchor, offset };
		}

		watch(context, async (entry, previous, onCleanup) => {
			if (!entry) return;
			const events = new AbortController();
			const { signal } = events;
			onCleanup(() => events.abort());
			await nextTick();
			const element = menu.value;
			if (signal.aborted || !element) return;
			const list = entry.anchor.closest(".paperless-content");
			function position() {
				const anchor = entry.anchor.getBoundingClientRect();
				const bounds = list.getBoundingClientRect();
				const viewportWidth = document.documentElement.clientWidth;
				if (!entry.anchor.isConnected || anchor.bottom <= Math.max(0, bounds.top)
					|| anchor.top >= Math.min(window.innerHeight, bounds.bottom)
					|| anchor.right <= Math.max(0, bounds.left) || anchor.left >= Math.min(viewportWidth, bounds.right)) {
					close();
					return;
				}
				const { width, height } = element.getBoundingClientRect();
				const x = anchor.left + (entry.offset?.x || 0);
				const y = entry.offset ? anchor.top + entry.offset.y : anchor.bottom;
				element.style.left = Math.max(4, Math.min(x, viewportWidth - width - 4)) + "px";
				element.style.top = Math.max(4, Math.min(y, window.innerHeight - height - 4)) + "px";
			}
			position();
			if (!context.value) return;
			element.querySelector("button").focus({ preventScroll: true });
			document.addEventListener("pointerdown", event => {
				if (!element.contains(event.target) && !entry.trigger.contains(event.target)) close();
			}, { capture: true, signal });
			window.addEventListener("resize", position, { signal });
			window.addEventListener("scroll", position, { capture: true, signal });
		});

		function menuKeys(event) {
			if (event.key === "Tab") return close(true);
			if (event.key === "Escape") {
				event.preventDefault();
				return close(true);
			}
			const buttons = Array.from(menu.value.querySelectorAll("button"));
			const index = buttons.indexOf(event.target);
			const target = {
				Home: 0, End: buttons.length - 1, ArrowDown: (index + 1) % buttons.length,
				ArrowUp: (index - 1 + buttons.length) % buttons.length,
			}[event.key];
			if (target != null) {
				event.preventDefault();
				buttons[target].focus();
			}
		}

		function chooseFolder() {
			const field = folderField();
			field.description = __("Leave empty to open Home.");
			frappe.prompt(field, ({ folder }) => browse(folder || ""), __("Choose Folder"), __("Open", null, "DMS action"));
		}

		async function manage(operation, row) {
			close(true);
			if (!canLeave()) return;
			if (operation === "open") return browse(row.folder_id, true);
			const accessOnly = operation === "access";
			if (accessOnly) operation = "update";
			const editing = operation === "update";
			const parent = filters.folder;
			let access = { inherit: true, assignments: {}, version: "" };
			if (accessOnly) {
				try {
					access = await card.cardRequest("dinext_dms.folders.get_folder_access", { folder: row.folder_id });
				} catch (error) {
					frappe.msgprint(card.failureMessage(error, __("Folder access settings are unavailable.")));
					await refresh();
					return;
				}
			}
			const editor = frappe.dinext_dms.accessSettings;
			const titles = { create: __("New Folder"), update: __("Edit Folder"), move: __("Move Folder"), delete: __("Delete Folder") };
			const actions = { create: __("Create"), update: __("Save"), move: __("Move"), delete: __("Delete") };
			let fields;
			if (operation === "move") {
				fields = [{ ...folderField(), fieldname: "parent", label: __("Destination Folder"),
					reqd: Number(!canMoveToRoot.value),
					description: canMoveToRoot.value ? __("Leave empty to move to Home.") : "",
					filter_description: __("Writable folders outside the selected folder"),
					get_query: () => ({ query: folderQuery, filters: { move_folder: row.folder_id } }),
				}];
			} else if (operation === "delete") {
				fields = [{ fieldname: "confirmation", fieldtype: "HTML",
					options: frappe.utils.escape_html(__("Delete folder {0}?", [row.document_name])) }];
			} else if (accessOnly) {
				fields = [];
			} else {
				fields = [
					{ fieldname: "title", fieldtype: "Data", label: __("Folder Name"), reqd: 1, default: editing ? row.document_name : "" },
					{ fieldname: "is_private", fieldtype: "Check", label: __("Is Private"), default: editing ? Number(row.is_private) : 0 },
				];
				if (editing) fields.push({ fieldname: "is_dms", fieldtype: "Check", label: __("Is DMS"), default: 1 });
			}
			if (accessOnly || operation === "create") {
				const lookup = (doctype, text) => card.cardRequest("dinext_dms.folders.get_access_subjects", {
					doctype, text, folder: accessOnly ? row.folder_id : "", parent: parent || "",
				});
				fields.push(...editor.folderFields(access, lookup));
			}
			fields.push({ fieldname: "feedback", fieldtype: "HTML" });
			const dialog = card.showDialog(accessOnly ? __("Configure Folder Access") : titles[operation],
				fields, actions[operation], async values => {
				const args = { operation, folder: row?.folder_id };
				if (operation === "create") args.parent = parent || "";
				if (operation === "move") args.parent = values.parent || "";
				if (!accessOnly && (operation === "create" || editing)) {
					Object.assign(args, { title: values.title, is_private: Number(values.is_private) });
					if (editing) args.is_dms = Number(values.is_dms);
				}
				if (accessOnly || (operation === "create" && !values.inherit)) {
					const assignments = values.inherit ? access.assignments : editor.assignments(values);
					if (!editor.check(editor.assignments(assignments))) return false;
					args.access = JSON.stringify({ inherit: Boolean(values.inherit), assignments, version: access.version });
				}
				const feedback = dialog.fields_dict.feedback.$wrapper;
				feedback.empty();
				try {
					await card.cardRequest("dinext_dms.folders.manage_folder", args, { write: true });
				} catch (error) {
					feedback.attr("role", "alert").addClass("text-danger")
						.text(card.failureMessage(error, __("Could not update the folder. Check your access and try again.")));
					if ([403, 404].includes(error.status)) await refresh();
					return false;
				}
				await refresh();
			});
			dialog.show();
		}

		const navigation = {
			template: `
				<nav v-if="filters.folder_mode" class="dms-folder-trail" :aria-label="__('Folder path')">
					<button v-if="breadcrumbs.length" type="button" class="btn btn-default btn-sm" data-folder-up
						:title="__('Up one folder')" :aria-label="__('Up one folder')" @click="browse(parent)">
						<i class="fa fa-level-up" aria-hidden="true"></i>
					</button>
					<button type="button" class="btn btn-link btn-sm" data-folder-home
						:aria-current="!filters.folder && !unavailable ? 'page' : undefined" @click="browse('')">{{ __('Home') }}</button>
					<template v-for="(crumb, index) in breadcrumbs" :key="crumb.name">
						<i class="fa fa-angle-right" aria-hidden="true"></i>
						<button type="button" class="btn btn-link btn-sm"
							:aria-current="index === breadcrumbs.length - 1 ? 'page' : undefined"
							@click="browse(crumb.name)">{{ crumb.label }}</button>
					</template>
					<button v-if="unavailable" type="button" class="btn btn-default btn-sm" @click="chooseFolder">{{ __('Choose Folder') }}</button>
				</nav>
				<Teleport to="body">
					<div v-if="context" ref="menu" role="menu" :aria-label="__('Actions for folder {0}', [context.row.document_name])"
						aria-describedby="dms-folder-menu-privacy" class="dropdown-menu show dms-folder-menu" @keydown="menuKeys">
						<div class="dropdown-header">
							<strong>{{ context.row.document_name }}</strong>
							<small id="dms-folder-menu-privacy">{{ context.row.is_private ? __('Private') : __('Public') }}</small>
						</div>
						<button type="button" role="menuitem" class="dropdown-item" data-folder-action="open" @click="manage('open', context.row)">{{ __('Open', null, 'DMS action') }}</button>
						<button v-if="context.row.can_write" type="button" role="menuitem" class="dropdown-item" data-folder-action="edit" @click="manage('update', context.row)">{{ __('Edit Folder') }}</button>
						<button v-if="context.row.can_write" type="button" role="menuitem" class="dropdown-item" data-folder-action="access" @click="manage('access', context.row)">{{ __('Configure Folder Access') }}</button>
						<button v-if="context.row.can_move" type="button" role="menuitem" class="dropdown-item" data-folder-action="move" @click="manage('move', context.row)">{{ __('Move Folder') }}</button>
						<button v-if="context.row.can_delete" type="button" role="menuitem" class="dropdown-item text-danger" data-folder-action="delete" @click="manage('delete', context.row)">{{ __('Delete Folder') }}</button>
					</div>
				</Teleport>`,
			setup: () => ({
				__, filters, breadcrumbs, unavailable, browse, chooseFolder, context, menu, menuKeys, manage,
				parent: computed(() => breadcrumbs.value.at(-2)?.name || ""),
			}),
		};

		const item = {
			props: ["row"],
			template: `
				<div ref="marker" class="dms-folder-item">
					<Teleport v-if="icon" :to="icon">
						<span class="dms-folder-art" aria-hidden="true">
							<i class="fa fa-folder dms-folder-symbol"></i>
							<span v-if="images.length" class="dms-folder-collage">
								<img v-for="src in images" :key="src" :src="src" alt="" loading="lazy" decoding="async"
									@error="failed.add(src)" />
							</span>
						</span>
					</Teleport>
					<button type="button" class="dms-folder-title" data-dms-open-folder
						@click.stop="browse(row.folder_id, true)" @keydown="keyboard">{{ row.document_name }}</button>
					<button ref="trigger" type="button" class="btn btn-default btn-sm dms-folder-more"
						data-dms-folder-menu aria-haspopup="menu" :aria-expanded="context?.row.folder_id === row.folder_id"
						:aria-label="__('Actions for folder {0}', [row.document_name])" :title="__('Folder actions')"
						@click.stop="openMenu(row, $event, trigger)" @keydown="keyboard">
						<i class="fa fa-ellipsis-h" aria-hidden="true"></i>
					</button>
					<small v-if="filters.search && row.folder_path" class="dms-folder-path">{{ row.folder_path }}</small>
				</div>`,
			setup(props) {
				const marker = ref(null);
				const icon = shallowRef(null);
				const trigger = ref(null);
				const failed = Vue.reactive(new Set());
				const images = computed(() => (props.row.thumbnails || []).slice(0, 4).filter(url => !failed.has(url)));
				let host;
				const show = event => openMenu(props.row, event, trigger.value);
				Vue.onMounted(() => {
					host = marker.value.closest(".paperless-card, .paperless-large-card, tr");
					icon.value = host?.querySelector(".doc-icon-wrapper, .list-icon");
					host?.addEventListener("contextmenu", show);
				});
				Vue.onBeforeUnmount(() => host?.removeEventListener("contextmenu", show));
				function keyboard(event) {
					if (event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
						openMenu(props.row, event, event.currentTarget);
					}
				}
				return { __, marker, icon, trigger, images, failed, browse, openMenu, keyboard, context, filters };
			},
		};

		return { navigation, item, clear, apply, canCreate, unavailable, create: () => manage("create") };
	}

	frappe.provide("frappe.dinext_dms");
	frappe.dinext_dms.documentFolders = { setup };
})();
