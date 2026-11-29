import { loginDeskSession, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const footer = ".managed-sidebar .sidebar-footer";

function openCard(document, revision, theme) {
	const query = new URLSearchParams({ document, revision });
	visitDesk(consolePath + "?" + query);
	cy.window().then((win) => win.frappe.ui.set_theme(theme));
	cy.get("html").should("have.attr", "data-theme", theme);
}

function checkDialog(action, label, icon) {
	const button = footer + ' [data-action="' + action + '"]';
	cy.get(button).should(($button) => {
		expect($button.attr("aria-label")).to.equal(label);
		expect($button.attr("title")).to.equal(label);
	}).find("i." + icon).should("be.visible");
	cy.get(button).click();
	cy.contains(".modal.show .modal-title", label).closest(".modal").find(".btn-modal-close").click();
}

function checkTrash(selector, message) {
	cy.get(footer + " " + selector)
		.should(($button) => {
			expect($button.css("background-color")).to.equal("rgb(148, 31, 31)");
			expect($button.css("color")).to.equal("rgb(255, 255, 255)");
		}).click();
	cy.contains(".modal.show", message).contains("button", /^No$/).click();
}

describe("Document sidebar button styles", () => {
	it("uses the native icons and the Desk dark red trash button in both themes", () => {
		const managed = Cypress.env("dmsNativeTools").share;
		const { nativeDocument, nativeVersion } = Cypress.env("dmsDeskAttachments");
		loginDeskSession("Administrator");

		for (const theme of ["light", "dark"]) {
			openCard(managed.document, managed.revision, theme);
			checkDialog("new-revision", "New Revision", "fa-upload");
			checkDialog("external-links", "External share links", "fa-share-alt");
			checkTrash('[data-action="trash"]', "Move this document to trash?");

			openCard(nativeDocument, nativeVersion, theme);
			checkTrash("> button.btn-danger:has(> .fa-trash)", "Move selected documents to trash?");
		}
	});
});
