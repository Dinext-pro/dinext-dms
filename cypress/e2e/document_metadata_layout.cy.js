import { openNative, editor, picker } from "../support/document_form";
import { loginDeskSession, visitDesk } from "../support/desk";

const fields = ".paperless-sidebar .dms-card-layout";
const save = '.paperless-sidebar [data-action="save-edit"]';
const edit = '.paperless-sidebar [data-action="edit"]';
const tab = ' [role="tab"][data-fieldname="custom_dms_test_layout"]';
const mode = fields + ' select[data-fieldname="custom_dms_test_mode"]';
const reference = fields + ' input[data-fieldname="custom_dms_test_reference"]';

describe("Document metadata and category overrides", () => {
	it("applies field visibility and all three Frappe dependency settings", () => {
		const { show } = Cypress.env("dmsMetadataLayout");
		openNative(editor, show.document, show.revision);
		cy.get(".dms-card-layout" + tab).should("be.visible").click();
		cy.get(edit).click();
		cy.get(mode).should("be.visible").select("");
		cy.get(fields + ' [data-fieldname="custom_dms_test_reference"]').should("not.be.visible");
		cy.get(mode).select("Editable");
		cy.get(reference).should("be.visible").and("be.enabled");
		cy.get(fields + ' [role="tab"][data-fieldname="dms_preview"]').click();
		cy.get(save).click();
		cy.contains(fields + " .form-message", "Fill in").should("be.visible");
		cy.get(fields + tab).should("have.attr", "aria-selected", "true");
		cy.get(mode).should("have.value", "Editable");
		cy.get(mode).select("Locked");
		cy.get(reference).should("not.be.visible");
		cy.get(mode).select("Editable");
		cy.get(reference).type("DMS-LOCAL-DEMO reference");
		cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("metadataSave");
		cy.intercept("GET", "**/api/method/dinext_dms.console.open_document*").as("savedRevision");
		cy.get(save).click();
		cy.wait("@metadataSave").then(({ response }) => {
			expect(response.statusCode, response.body?._server_messages).to.eq(200);
			const saved = response.body.message.revision;
			expect(saved).to.be.a("string").and.not.eq(show.revision);
			cy.wait("@savedRevision", { requestTimeout: Cypress.config("defaultCommandTimeout") }).then(({ request, response }) => {
				expect(new URL(request.url).searchParams.get("revision")).to.eq(saved);
				expect(response.body.message.selected_revision).to.eq(saved);
			});
			cy.get(picker).should("have.value", saved);
		});
		cy.get(".dms-card-layout" + tab).click();
		cy.contains(".dms-card-layout", "DMS-LOCAL-DEMO reference").should("be.visible");
	});

	it("edits a grid cell while keeping the computed column and row identities", () => {
		const { grid } = Cypress.env("dmsMetadataLayout");
		const rows = fields + ' [data-fieldname="custom_dms_test_lines"] .grid-body .grid-row';
		const read = revision => cy.request({
			url: "/api/method/dinext_dms.console.get_revision_fields", qs: { document: grid.document, revision },
		}).its("body.message.values.custom_dms_test_lines");
		openNative(editor, grid.document, grid.revision);
		read(grid.revision).then(initial => {
			cy.get(fields + tab).click();
			cy.get(edit).click();
			cy.get(rows).should("have.length", 2).first().within(() => {
				cy.get('[data-fieldname="quantity"]').first().click();
				cy.get('input[data-fieldname="quantity"]:visible').clear().type("7").blur();
				cy.get('input[data-fieldname="amount"]:visible:enabled:not([readonly])').should("not.exist");
			});
			cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("gridSave");
			cy.get(save).click();
			cy.wait("@gridSave").then(({ response }) => {
				expect(response.statusCode, response.body?._server_messages).to.eq(200);
			});
			cy.get(picker).should("not.have.value", grid.revision).invoke("val").then(revision => read(revision))
				.then(saved => {
					expect(saved.map(row => row._row_id)).to.deep.equal(initial.map(row => row._row_id));
					expect(saved.map(row => [row.quantity, row.amount])).to.deep.equal([[7, 8], [3, 8]]);
				});
		});
	});

	it("identifies the field when a configured rule has unsupported syntax", () => {
		loginDeskSession("Administrator");
		visitDesk("/app/custom-field");
		cy.window().then((win) => win.frappe.new_doc("Custom Field"));
		cy.window().its("cur_frm.doctype").should("eq", "Custom Field");
		cy.window().then((win) => win.cur_frm.set_value({
			dt: "Document",
			label: "Synthetic DMS condition",
			fieldtype: "Data",
			mandatory_depends_on: "eval:doc.category.includes('Archive')",
		}));
		cy.intercept("POST", "**/api/method/frappe.desk.form.save.savedocs").as("saveCustomField");
		cy.window().then((win) => { win.cur_frm.save(); });
		cy.wait("@saveCustomField").its("response.statusCode").should("eq", 417);
		cy.contains(".msgprint", "Unsupported field condition for Synthetic DMS condition").should("be.visible");
		cy.window().its("cur_frm.doc.__islocal").should("be.ok");
	});

	it("uses the same metadata tab and hides the field in the second category", () => {
		const { hide } = Cypress.env("dmsMetadataLayout");
		openNative(editor, hide.document, hide.revision);
		cy.get(".dms-card-layout" + tab).click();
		cy.get(edit).click();
		cy.get(mode).select("Editable");
		cy.get(reference).should("not.exist");
	});
});
