(() => {
	const assets = "/assets/dinext_dms/";
	const managed = (frm) => frm.doc.custom_document_management_provider === "dinext_dms";
	const formRoute = (name) => {
		const [view, type, record] = frappe.get_route();
		return view === "Form" && type === "Document" && record === name;
	};

	class DocumentCardForm {
		constructor(frm) {
			this.frm = frm;
			this.name = frm.doc.name;
			this.active = true;
			this.generation = 0;
			this.$area = $('<div class="dms-form-card">').prependTo(frm.layout.wrapper);
			this.$metadata = $('<section class="dms-form-metadata">').appendTo(frm.layout.wrapper);
			$(frm.page.wrapper).addClass("dms-managed-form").on("hide.dmsDocument", () => this.destroy());
			frm.disable_form();
		}

		destroy() {
			this.active = false;
			this.buttons?.unmount();
			this.viewer?.unmount();
			this.$area.remove();
			this.$metadata.remove();
			$(this.frm.page.wrapper).removeClass("dms-managed-form dms-form-pending").off("hide.dmsDocument");
			if (this.frm.dms_card === this) this.frm.dms_card = null;
		}

		async load(requested, initial) {
			const generation = ++this.generation;
			this.buttons?.unmount();
			this.viewer?.unmount();
			this.buttons = this.viewer = null;
			this.$area.empty();
			this.$metadata.empty();
			this.frm.clear_custom_buttons();
			this.frm.page.set_title(__("Document"));
			this.frm.page.clear_indicator();
			$(this.frm.page.wrapper).addClass("dms-form-pending");
			try {
				await frappe.require([
					assets + "css/document_form.css", assets + "js/document_card.js",
					assets + "js/target_picker.js", assets + "js/native_features.js",
				]);
				if (!window.Vue?.compile) await frappe.require("/assets/document_management/js/vendor/vue.global.prod.js");
				const card = frappe.dinext_dms.documentCard;
				const [detail, settings] = await Promise.all([
					initial || card.consoleRequest("get_document", {document: this.name}),
					card.consoleRequest("options"),
				]);
				if (!this.active || generation !== this.generation || !formRoute(this.name)) return;
				const selected = requested ? detail.history.find((row) => row.name === requested)
					: detail.effective || detail.working || detail.history[0];
				if (!selected) throw new Error("unavailable");
				this.detail = detail;
				this.settings = settings;
				this.render(selected);
			} catch {
				if (this.active && generation === this.generation) this.$area.text(__("Document is unavailable."));
			}
		}

		render(item) {
			const {frm, detail} = this;
			const card = frappe.dinext_dms.documentCard;
			const doc = card.present(item, detail);
			const afterSave = (name, revision) => this.active && formRoute(name) && this.load(revision);
			const tools = frappe.dinext_dms.documentTools({
				request: card.request, showDialog: card.showDialog,
				manageShares: (row) => frappe.document_management.helpers.manage_share_links(row, card.shareMethods),
				refresh: () => {}, selectDocument: () => this.active && frappe.set_route("List", "Document"),
			});
			const url = new URL(window.location.href);
			url.searchParams.set("revision", item.name);
			window.history.replaceState(window.history.state, "", url);
			$(frm.page.wrapper).removeClass("dms-form-pending");
			frm.layout.tabs.find((tab) => tab.df.fieldname === "tab_details")?.set_active();
			const fields = { title: item.title, document_code: item.document_number, status: item.state,
				current_version: item.number, category: detail.category, party_type: doc.party_type, party_name: doc.party_name };
			for (const [key, value] of Object.entries(fields)) {
				frm.doc[key] = value;
				frm.refresh_field(key);
			}
			frm.page.set_title(item.title);
			frm.toolbar.set_indicator();
			const select = frappe.ui.form.make_control({
				parent: this.$area, render_input: true, df: {
					fieldtype: "Select", fieldname: "dms_form_revision", label: __("Revision"),
					options: detail.history.map((row) => ({value: row.name, label: card.revisionLabel(row, detail)})),
				},
			});
			select.set_input(item.name);
			select.$input.attr("aria-label", __("Revision")).on("change.dms", () => this.load(select.get_value()));
			const busy = window.Vue.ref(false);
			const availableActions = card.documentActions(this.settings, detail, item, afterSave, tools, url.searchParams.get("page"));
			const workflowActions = card.workflowActions(detail, item, afterSave);
			const runAction = async (run) => {
				if (busy.value || !this.active || !formRoute(this.name)) return;
				busy.value = true;
				try { await run(); }
				catch { card.showError(); }
				finally { busy.value = false; }
			};
			this.buttons = window.Vue.createApp({
				template: card.actionTemplate,
				setup: () => ({ __, workflowActions, availableActions, busy, runAction }),
			});
			this.buttons.mount($('<div class="dms-form-actions">').appendTo(this.$area)[0]);
			this.showMetadata(doc);
			void this.showPreview(doc, this.generation);
		}

		showMetadata(doc) {
			const $list = $('<dl class="dms-form-properties">').appendTo(this.$metadata);
			const entry = (label, value) => {
				if (!value) return;
				const $pair = $("<div>").appendTo($list);
				$("<dt>").text(label).appendTo($pair);
				$("<dd>").append(value).appendTo($pair);
			};
			for (const [label, value] of [
				[__("Document #"), doc.name], [__("Company"), doc.company], [__("Tags"), (doc.tags || []).map((tag) => tag.name).join(", ")],
				[__("Expiry Date"), doc.expiry_date && frappe.datetime.str_to_user(doc.expiry_date)],
				[__("Review Date"), doc.review_date && frappe.datetime.str_to_user(doc.review_date)],
			]) if (value) entry(label, document.createTextNode(value));
			for (const ref of this.detail.references) {
				entry(__("Related Records"), $("<a>").attr("href", frappe.utils.get_form_link(ref.doctype, ref.name))
					.text(__(ref.doctype) + " · " + ref.name));
			}
		}

		async showPreview(doc, generation) {
			if (!doc.document_download) {
				this.$metadata.append($('<p class="text-muted">').text(__("PDF preview is unavailable.")));
				return;
			}
			try {
				if (!window.LoanManagerPdfSearchViewer) await frappe.require("/assets/document_management/js/pdf_search_viewer.v5_7_284_10.js");
				if (!this.active || generation !== this.generation) return;
				const $section = $('<section class="dms-form-preview">').appendTo(this.$metadata);
				if (frappe.document_management.helpers.is_office(doc.original_file)) {
					$("<p>").addClass("alert alert-warning").text(__("This PDF preview was generated from the Office original. Download the original to see its exact formatting.")).appendTo($section);
				}
				const $full = $('<button type="button" class="btn btn-xs btn-default">').attr("aria-label", __("Toggle Full Screen"))
					.text(__("Toggle Full Screen")).appendTo($section);
				$full.on("click", () => document.fullscreenElement ? document.exitFullscreen() : $section[0].requestFullscreen());
				const component = window.LoanManagerPdfSearchViewer.createVueComponent(window.Vue);
				const page = Number(new URLSearchParams(window.location.search).get("page"));
				this.viewer = window.Vue.createApp(component, {src: doc.document_download, page: page > 0 ? page : 1, maxScale: 3});
				this.viewer.mount($("<div>").appendTo($section)[0]);
			} catch {
				if (this.active && generation === this.generation) this.$metadata.append($("<p>").text(__("PDF preview is unavailable.")));
			}
		}
	}

	frappe.ui.form.on("Document", {
		refresh(frm) {
			frm.dms_card?.destroy();
			if (!managed(frm)) {
				if (frm.is_new() && (frappe.session.user === "Administrator" || frappe.user.has_role("Dinext DMS Editor"))) {
					frm.add_custom_button(__("New DMS Document"), async () => {
						await frappe.require(assets + "js/document_card.js");
						await frappe.dinext_dms.documentCard.createFromDesk();
					});
				}
				return;
			}
			const data = frm.doc.__onload?.dinext_document;
			if (data) delete frm.doc.__onload.dinext_document;
			frm.dms_card = new DocumentCardForm(frm);
			return frm.dms_card.load(new URLSearchParams(window.location.search).get("revision"), data);
		},
	});
})();
