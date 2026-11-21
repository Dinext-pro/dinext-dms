import { login, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const footer = ".managed-sidebar .sidebar-footer";
const reviewer = Cypress.env("dmsApprovalReviewer") || "localhost-dms-reviewer1@example.test";
const documentTitle = Cypress.env("dmsApprovalTitle") || "DMS Local Demo Controlled Document";

function findDocument() {
	visitDesk(consolePath);
	cy.get(".paperless-toolbar .search-box input").type(documentTitle);
	return cy.contains(".paperless-card", documentTitle);
}

describe("Compact document actions", () => {
	it("shows a personal marker and keeps the revision actions in a single icon row", () => {
		login(reviewer);
		findDocument().find(".doc-action-marker").click();
		cy.get("#dms-console-revision option:checked").should("contain.text", "Working Revision");
		for (const theme of ["light", "dark"]) {
			cy.window().then((win) => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			cy.get(footer).find("button, a").should(($actions) => {
				const labels = [...$actions].map((item) => item.getAttribute("aria-label"));
				expect(labels).to.include.members(["Approve", "Reject", "Add Reference", "Copy Link", "Download Original File"]);
				expect(labels).not.to.include("Open Revision");
				const top = $actions[0].getBoundingClientRect().top;
				for (const action of $actions) {
					expect(action.textContent.trim()).to.equal("");
					expect(action.title).to.equal(action.getAttribute("aria-label"));
					expect(action.getBoundingClientRect().top).to.be.closeTo(top, 1);
					expect(action.getBoundingClientRect().width).to.be.at.most(36);
				}
			});
		}
	});
});
