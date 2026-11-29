import { data, editor, openNative, picker, reader } from "../support/document_form";

const sidebar = ".paperless-sidebar";
const fields = sidebar + " .dms-card-layout";
const action = (name) => sidebar + ' [data-action="' + name + '"]';
const tab = (name) => fields + ' [role="tab"][data-fieldname="' + name + '"]';
const description = fields + ' [data-fieldname="description"] .ql-editor[contenteditable="true"]';
const ocr = fields + ' textarea[data-fieldname="ocr_content"]';
const endpoint = "**/api/method/dinext_dms.console.edit_document";

function editFromPreview() {
	cy.get(tab("dms_preview")).click();
	cy.get(action("edit")).click();
	cy.get(action("save-edit"), { timeout: 4000 }).should("be.visible");
	cy.get(".dms-document-editor.show").should("not.exist");
	cy.get(tab("dms_preview")).should("have.attr", "aria-selected", "false");
}

function enterFields(note, text) {
	cy.get(tab("tab_notes")).click();
	cy.get(description).clear().type(note);
	cy.get(tab("tab_ocr")).click();
	cy.get(ocr).clear().type(text);
	cy.get(tab("tab_notes")).click();
	cy.get(description).should("have.text", note);
}

function changedFields(request) {
	const body = typeof request.body === "string" ? Object.fromEntries(new URLSearchParams(request.body)) : request.body;
	return typeof body.changes === "string" ? JSON.parse(body.changes) : body.changes;
}

describe("Inline edits across Document tabs", () => {
	for (const [width, theme] of [[1440, "light"], [1440, "dark"], [390, "light"], [390, "dark"]]) {
		it("saves all tabs in one request and cancels together on " + width + "px " + theme + " Desk", () => {
			const { document, v2 } = data();
			const suffix = width + " " + theme + " " + Date.now();
			const note = "DMS-LOCAL-DEMO description " + suffix;
			const text = "DMS-LOCAL-DEMO OCR " + suffix;
			cy.viewport(width, 900);
			openNative(editor, document, v2);
			cy.window().then(win => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			editFromPreview();
			enterFields(note, text);
			cy.get(tab("tab_ocr")).click();
			cy.get(ocr).should("have.value", text);
			cy.get(sidebar + " .btn-close-sidebar").click();
			cy.get(action("save-edit")).should("be.visible");
			cy.get(ocr).should("have.value", text);

			cy.intercept("POST", endpoint).as("saveDocument");
			cy.get(tab("dms_preview")).click();
			cy.get(action("save-edit")).click();
			cy.wait("@saveDocument").then(({ request, response }) => {
				expect(response.statusCode).to.equal(200);
				const changes = changedFields(request);
				expect(changes.description).to.contain(note);
				expect(changes.ocr_content).to.equal(text);
			});
			cy.get(action("edit")).should("be.visible");
			cy.get(picker).should("have.value", v2);

			editFromPreview();
			enterFields(note + " cancelled", text + " cancelled");
			cy.get(tab("dms_preview")).click();
			cy.get(action("cancel-edit")).click();
			cy.get(action("edit")).should("be.visible");
			cy.get(tab("tab_notes")).click();
			cy.contains(fields + ' [data-fieldname="description"]', note).should("be.visible");
			cy.contains(fields, note + " cancelled").should("not.exist");
			cy.get(tab("tab_ocr")).click();
			cy.contains(fields + ' [data-fieldname="ocr_content"]', text).should("be.visible");
			cy.contains(fields, text + " cancelled").should("not.exist");
			cy.get("@saveDocument.all").should("have.length", 1);
			cy.document().should(d => expect(d.documentElement.scrollWidth).to.be.at.most(d.documentElement.clientWidth + 1));
		});
	}

	it("keeps the selection, filters and field values when navigation is blocked", () => {
		const { document, v1, v2, title, tag } = data();
		const note = "DMS-LOCAL-DEMO pending description";
		const text = "DMS-LOCAL-DEMO pending OCR";
		const query = ".paperless-toolbar .search-box input";
		const working = '.paperless-toolbar [data-dms-revision-filter="working"]';
		const views = '.paperless-toolbar select[aria-label="Saved views"]';
		openNative(editor, document, v2);
		cy.window().then(win => win.frappe.call("dinext_dms.console.save_saved_view", {
			view_name: "DMS-LOCAL-DEMO Inline " + Date.now(),
			filters: JSON.stringify({ query: "another query", scope: "working" }),
		})).its("message.name").as("otherView");
		cy.reload();
		cy.get(picker).should("have.value", v2);
		editFromPreview();
		enterFields(note, text);

		cy.get(sidebar + " .btn-close-sidebar").click();
		cy.contains(sidebar + ' [role="status"]', "Save or cancel your changes.").should("be.visible");
		cy.get(picker).select(v1).should("have.value", v2);
		cy.get(".paperless-card, .paperless-list-card, .paperless-table tbody tr")
			.filter((_, row) => !row.textContent.includes(title)).first().click();
		cy.get(picker).should("have.value", v2);

		cy.get(query).focus().type("X");
		cy.get(query).should("have.value", "");
		cy.get(working).click().should("have.attr", "aria-pressed", "false");
		cy.get(query).focus();
		cy.get(".categories-dropdown-btn").click();
		cy.contains(".categories-dropdown-menu label", "DMS Acceptance Archive")
			.find("input").click().should("not.be.checked");
		cy.get(".categories-dropdown-btn").click();
		cy.get(query).focus();
		cy.get(".tags-dropdown-btn").click();
		cy.contains(".tags-dropdown-menu label", tag).find("input").click().should("not.be.checked");
		cy.get(".tags-dropdown-btn").click();
		cy.get("@otherView").then(name => {
			cy.get(query).focus();
			cy.get(views).select(name).should("have.value", "");
		});
		cy.location("search").should("include", "document=" + document).and("include", "revision=" + v2);

		cy.get(query).focus();
		cy.get('.paperless-toolbar button[title="Save current view"]').click();
		cy.get(".modal.show").should("not.exist");
		cy.get(tab("tab_notes")).click();
		cy.get(description).should("have.text", note);
		cy.get(tab("tab_ocr")).click();
		cy.get(ocr).should("have.value", text);

		cy.get(action("cancel-edit")).click();
		cy.get(picker).select(v1).should("have.value", v1);
		cy.get("@otherView").then(view => cy.window().then(win =>
			win.frappe.call("dinext_dms.console.delete_saved_view", { view })
		));
	});

	it("locks the fields during a save and keeps both tabs on rejection", () => {
		const { document, v2 } = data();
		const note = "DMS-LOCAL-DEMO pending save description";
		const text = "DMS-LOCAL-DEMO pending save OCR";
		openNative(editor, document, v2);
		editFromPreview();
		enterFields(note, text);
		cy.intercept("POST", endpoint, {
			delay: 3500, statusCode: 409, body: { exc_type: "TimestampMismatchError" },
		}).as("failedEdit");
		cy.get(action("save-edit")).click();
		cy.get(fields, { timeout: 2500 }).should("have.attr", "inert");
		cy.get(action("cancel-edit")).should("be.disabled");
		cy.wait("@failedEdit").its("response.statusCode").should("eq", 409);
		cy.get(fields).should("not.have.attr", "inert");
		cy.get(tab("tab_notes")).click();
		cy.get(description).should("have.text", note);
		cy.get(tab("tab_ocr")).click();
		cy.get(ocr).should("have.value", text);
		cy.get(action("cancel-edit")).click();
	});

	it("keeps the published OCR and editing rights separate for the reader", () => {
		const { document, v1, v2 } = data();
		openNative(reader, document, v1);
		cy.get(picker).find(`option[value="${v2}"]`).should("not.exist");
		cy.get(action("edit")).should("not.exist");
		cy.get(tab("tab_ocr")).click();
		cy.get(fields + ' [data-fieldname="ocr_content"]').should("be.visible");
		cy.contains(fields, "DMS-LOCAL-DEMO OCR ").should("not.exist");
	});
});
