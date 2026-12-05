(() => {
	const module = "dinext_dms.desk_attachments.";
	const assets = "/assets/dinext_dms/js/";
	const documentUrl = ({ document, revision }) => "/app/document-management-console?" +
		new URLSearchParams(revision ? { document, revision } : { document });
	const attachmentContext = (frm) => frm.get_docinfo().dms_attachments;
	const recordContext = (frm) => ({ doctype: frm.doctype, name: frm.docname });
	const relatedButtons = new WeakMap();

	function syncRelatedDocuments(frm) {
		const label = __("Documents");
		const group = __("View");
		const previous = relatedButtons.get(frm);
		const ownsButton = previous && frm.custom_buttons[label] === previous.button;
		if (ownsButton && previous.name !== frm.docname) frm.remove_custom_button(label, group);
		if (frm.is_new() || !attachmentContext(frm)?.has_related_documents) {
			if (ownsButton && previous.name === frm.docname) frm.remove_custom_button(label, group);
			relatedButtons.delete(frm);
			return;
		}
		if (frm.custom_buttons[label]) return;
		const route = new URLSearchParams({ target_doctype: frm.doctype, target_name: frm.docname });
		if (frm.doctype === "Company") route.set("target_relation", "1");
		const button = frm.add_custom_button(label, () => {
			frappe.router.push_state("/app/document-management-console?" + route);
		}, group);
		relatedButtons.set(frm, { button, name: frm.docname });
	}

	function displayRows(frm, files) {
		const context = attachmentContext(frm);
		if (!context?.items.length) return files;
		return [
			...files.filter(({ name }) => !context.files[name]),
			...context.items.map((item) => ({ dms_document: item, file_name: "\0" + item.document })),
		];
	}

	function stillOpen(frm, context) {
		return window.cur_frm === frm && frm.docname === context.name;
	}

	async function updateAttachment(frm, context, document, action) {
		try {
			await frappe.xcall(module + action, { ...context, document });
		} catch {
			return false;
		}
		if (stillOpen(frm, context)) frm.sidebar.reload_docinfo();
		return true;
	}

	async function createDocument(frm) {
		const context = { ...recordContext(frm), company: attachmentContext(frm)?.company };
		await frappe.require([
			assets + "document_card.js", assets + "document_layout.js", assets + "file_picker.js",
		]);
		const card = frappe.dinext_dms.documentCard;
		const settings = await card.consoleRequest("options");
		if (!stillOpen(frm, context)) return;
		card.upload(settings, () => {
			if (stillOpen(frm, context)) frm.sidebar.reload_docinfo();
		}, context);
	}

	async function chooseDocument(frm) {
		const context = recordContext(frm);
		await frappe.require(assets + "target_picker.js");
		if (!stillOpen(frm, context)) return;
		const field = frappe.dinext_dms.targetPicker.recordField("document", __("Document"), "Document", "write", {
			reqd: 1,
		});
		const dialog = new frappe.ui.Dialog({
			title: __("Attach Existing Document"),
			fields: [field],
			primary_action_label: __("Attach"),
			async primary_action({ document }) {
				const button = dialog.get_primary_btn().prop("disabled", true);
				try {
					if (await updateAttachment(frm, context, document, "attach")) dialog.hide();
				} finally {
					button.prop("disabled", false);
				}
			},
		});
		dialog.show();
	}

	function preview(attachments, item) {
		if (!attachments.preview_attachment) {
			frappe.router.push_state(documentUrl(item));
			return;
		}
		const url = new URL(item.preview.url, window.location.origin);
		if (url.origin !== window.location.origin) return;
		// Preview Attachment determines the media type from the last URL suffix.
		url.hash = "preview." + item.preview.format;
		attachments.preview_attachment(url.href, frappe.utils.escape_html(item.title || item.document));
	}

	function attachmentRow(attachments, item) {
		const frm = attachments.frm;
		const context = recordContext(frm);
		const title = item.title || item.document;
		const link = $("<a>", { href: documentUrl(item), title, class: "ellipsis" }).text(title);
		const remove = item.can_detach && attachments.can_delete_attachment() ? () => {
			frappe.confirm(__("Remove this document from Attachments?"), () =>
				updateAttachment(frm, context, item.document, "detach"));
		} : null;
		const icon = item.preview ? null : frappe.utils.icon("small-file", "sm ml-0");
		const pill = frappe.get_data_pill(link.prop("outerHTML"), item.document, remove, icon);
		pill.find("a").on("click", (event) => {
			event.stopPropagation();
			if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
			event.preventDefault();
			frappe.router.push_state(documentUrl(item));
		});
		if (remove) {
			const label = __("Detach DMS Document");
			pill.find(".remove-btn").attr({ "aria-label": label, title: label, role: "button", tabindex: 0 })
				.on("keydown", (event) => {
					if (event.key === "Enter" || event.key === " ") {
						event.preventDefault();
						remove();
					}
				});
		}
		if (item.preview) {
			const label = __("Preview {0}", [title]);
			$("<button>", { type: "button", class: "btn btn-xs btn-secondary preview-btn",
				title: label, "aria-label": label }).html(frappe.utils.icon("es-line-preview", "sm"))
				.on("click", () => preview(attachments, item)).prependTo(pill);
		}
		$("<li>", { class: "attachment-row dms-attachment-row", "data-document": item.document })
			.append(pill).insertAfter(attachments.add_attachment_wrapper);
	}

	function addMenu(attachments) {
		const group = $('<div class="dropdown dms-attachment-menu"></div>');
		const label = __("Add DMS Document");
		$("<button>", { type: "button", class: "btn btn-link btn-xs icon-btn", title: label, "aria-label": label,
			"data-toggle": "dropdown", "aria-haspopup": "true", "aria-expanded": "false" })
			.html(frappe.utils.icon("small-file", "sm")).appendTo(group);
		const menu = $('<div class="dropdown-menu dropdown-menu-right"></div>').appendTo(group);
		const item = (label, action) => $("<button>", { type: "button", class: "dropdown-item" }).text(label)
			.on("click", () => action(attachments.frm)).appendTo(menu);
		const create = item(__("New DMS Document"), createDocument);
		const attach = item(__("Attach Existing Document"), chooseDocument);
		group.insertBefore(attachments.add_attachment_wrapper.find(".add-attachment-btn"));
		return { group, create, attach };
	}

	$(() => {
		$(document).on("form-refresh.dinext_dms", (_event, frm) => syncRelatedDocuments(frm));
		const Base = frappe.ui.form.Attachments;
		frappe.ui.form.Attachments = class extends Base {
			make() {
				super.make();
				this.dmsMenu = addMenu(this);
			}

			refresh() {
				super.refresh();
				syncRelatedDocuments(this.frm);
				const context = attachmentContext(this.frm);
				this.dmsMenu.create.toggle(Boolean(context?.can_create));
				this.dmsMenu.attach.toggle(Boolean(context?.can_attach));
				this.dmsMenu.group.toggle(Boolean(context?.can_create || context?.can_attach));
			}

			render_attachments(files) {
				return super.render_attachments(displayRows(this.frm, files));
			}

			setup_show_all_button(files) {
				return super.setup_show_all_button(displayRows(this.frm, files));
			}

			add_attachment(file) {
				if (file.dms_document) attachmentRow(this, file.dms_document);
				else super.add_attachment(file);
			}
		};

		const fileLink = "a.attached-file-link[href], a.attachment-gallery-file[href], .timeline-item a[href]";
		$(document).on("click.dinext_dms", fileLink, function (event) {
			const frm = window.cur_frm;
			const context = frm && attachmentContext(frm);
			if (!context || !Object.keys(context.files).length || !$(frm.wrapper).get(0)?.contains(this)) return;
			const matches = (frm.get_docinfo().attachments || []).filter((file) => {
				if (!file.file_url) return false;
				const href = new URL(frm.attachments.get_file_url(file), window.location.origin).href;
				return this.href === href || this.href === new URL(file.file_url, window.location.origin).href;
			});
			const destinations = new Set(matches.map(({ name }) => context.files[name] && documentUrl(context.files[name])));
			if (destinations.size !== 1 || destinations.has(undefined)) return;
			const [url] = destinations;
			event.preventDefault();
			if (this.target === "_blank" || event.metaKey || event.ctrlKey) window.open(url, "_blank", "noopener");
			else frappe.router.push_state(url);
		});
	});
})();
