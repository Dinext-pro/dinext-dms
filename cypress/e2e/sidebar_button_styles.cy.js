import { loginDeskSession, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const footer = ".managed-sidebar .sidebar-footer";

function openCard(document, revision) {
	const query = new URLSearchParams({ document, revision });
	visitDesk(consolePath + "?" + query);
}

function setTheme(theme) {
	cy.window().then((win) => win.frappe.ui.set_theme(theme));
	cy.get("html").should("have.attr", "data-theme", theme);
}

function checkDialog(action, label, icon, dialogTitle = label) {
	const button = footer + ' [data-action="' + action + '"]';
	cy.get(button).should(($button) => {
		expect($button.attr("aria-label")).to.equal(label);
		expect($button.attr("title")).to.equal(label);
	}).find("i." + icon).should("be.visible");
	cy.get(button).click();
	cy.contains(".modal.show .modal-title", dialogTitle).closest(".modal").find(".btn-modal-close").click();
}

function checkTrash(selector, message) {
	cy.get(footer + " " + selector)
		.should(($button) => {
			expect($button.css("background-color")).to.equal("rgb(148, 31, 31)");
			expect($button.css("color")).to.equal("rgb(255, 255, 255)");
			const button = $button[0];
			const bar = button.closest(".sidebar-footer");
			const { right, top, height } = button.getBoundingClientRect();
			const center = top + height / 2;
			const style = bar.ownerDocument.defaultView.getComputedStyle(bar);
			const rightEdge = bar.getBoundingClientRect().right
				- parseFloat(style.paddingRight) - parseFloat(style.borderRightWidth);
			expect(right, "trash is at the right edge").to.be.closeTo(rightEdge, 1);
			for (const action of Cypress.$(bar).find("button:visible, a:visible")) {
				if (action === button) continue;
				const box = action.getBoundingClientRect();
				const actionCenter = box.top + box.height / 2;
				const beforeTrash = actionCenter < center - 1
					|| (Math.abs(actionCenter - center) <= 1 && box.right <= right);
				expect(beforeTrash, action.getAttribute("aria-label") || action.textContent.trim()).to.be.true;
			}
		}).click();
	cy.contains(".modal.show", message).contains("button", /^No$/).click();
}

describe("Document sidebar button styles", () => {
	it("uses the native icons and the Desk dark red trash button in both themes", () => {
		const managed = Cypress.env("dmsNativeTools").share;
		const { nativeDocument, nativeVersion } = Cypress.env("dmsDeskAttachments");
		loginDeskSession("Administrator");

		openCard(managed.document, managed.revision);
		for (const theme of ["light", "dark"]) {
			setTheme(theme);
			checkDialog("new-revision", "New Revision", "fa-upload", "Upload");
			checkDialog("external-links", "External share links", "fa-share-alt");
			checkTrash('[data-action="trash"]', "Move this document to trash?");
		}

		openCard(nativeDocument, nativeVersion);
		for (const theme of ["light", "dark"]) {
			setTheme(theme);
			checkTrash("> button.btn-danger:has(> .fa-trash)", "Move selected documents to trash?");
		}
	});
});
