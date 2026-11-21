import { login, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const reviewer = Cypress.env("dmsApprovalReviewer") || "localhost-dms-reviewer1@example.test";
const revisions = "#dms-console-revision option:checked";
const marker = ".doc-action-marker";

describe("Personal workflow marker in the document list", () => {
	it("opens the assigned revision in every layout and disappears after voting", () => {
		const title = Cypress.env("dmsActionMarkerTitle");
		login(reviewer);
		visitDesk(consolePath);
		cy.get(".paperless-toolbar .search-box input").type(title);
		cy.contains(".paperless-card .doc-title", title).click();
		cy.get(revisions).should("contain.text", "Revision 1").and("contain.text", "Effective Revision");

		const layouts = [
			["Grid View", ".paperless-card"],
			["List Cards", ".paperless-large-card"],
			["Table View", ".paperless-list tbody tr"],
		];
		for (const theme of ["dark", "light"]) {
			cy.window().then((win) => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			for (const [view, selector] of layouts) {
				cy.get(`.view-toggles button[title="${view}"]`).click();
				cy.contains(selector, title).find(marker)
					.should("be.visible").and("contain.text", "Your action required").click();
				cy.get(revisions).should("contain.text", "Revision 2").and("contain.text", "Pending Approval");
				cy.location("pathname").should("eq", consolePath);
			}
		}

		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("vote");
		cy.get('.paperless-sidebar button[data-action^="vote-"][aria-label="Approve"]').click();
		cy.contains(".modal:visible button", /^Approve$/).click();
		cy.wait("@vote").its("response.statusCode").should("eq", 200);
		cy.contains(".paperless-list tbody tr", title).find(marker).should("not.exist");
		cy.contains(".paperless-list tbody tr", title).click();
		cy.get(revisions).should("contain.text", "Revision 1").and("contain.text", "Effective Revision");
	});
});
