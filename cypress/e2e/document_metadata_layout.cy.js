import { openNative, editor, picker } from "../support/document_form";

const modal = ".dms-document-editor.show";
const edit = '.paperless-sidebar [data-action="edit"]';
const tab = ' [role="tab"][data-fieldname="custom_dms_test_layout"]';
const mode = modal + ' select[data-fieldname="custom_dms_test_mode"]';
const reference = modal + ' input[data-fieldname="custom_dms_test_reference"]';

describe("Document metadata and category overrides", () => {
	it("applies field visibility and all three Frappe dependency settings", () => {
		const { show } = Cypress.env("dmsMetadataLayout");
		openNative(editor, show.document, show.revision);
		cy.get(".dms-card-layout" + tab).should("be.visible").click();
		cy.get(edit).click();
		cy.get(mode).should("be.visible").select("");
		cy.get(modal + ' [data-fieldname="custom_dms_test_reference"]').should("not.be.visible");
		cy.get(mode).select("Editable");
		cy.get(reference).should("be.visible").and("be.enabled");
		cy.get(modal).contains("button", /^Save$/).click();
		cy.contains("Missing Values Required").should("be.visible");
		cy.get(".modal.show .btn-modal-close").last().click();
		cy.get(mode).select("Locked");
		cy.get(reference).should("not.be.visible");
		cy.get(mode).select("Editable");
		cy.get(reference).type("DMS-LOCAL-DEMO reference");
		cy.get(modal).contains("button", /^Save$/).click();
		cy.get(picker).should("not.have.value", show.revision);
		cy.get(".dms-card-layout" + tab).click();
		cy.contains(".dms-card-layout", "DMS-LOCAL-DEMO reference").should("be.visible");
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
