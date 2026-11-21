import { login, visitDesk } from "../support/desk";

describe("DMS voting during an active delegation", () => {
	it("shows the delegated assignment and accepts a vote from the console", () => {
		const title = Cypress.env("dmsDelegateTitle");
		login("dms-delegated-reviewer");
		visitDesk("/app/document-management-console");
		cy.get(".paperless-toolbar button[aria-label='My Approvals']").click();
		cy.get(".paperless-toolbar .search-box input").type(title);
		cy.contains(".paperless-card", title).find(".doc-action-marker").click();
		cy.get("#dms-console-revision option:checked").should("contain.text", "Pending Approval");
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("vote");
		cy.get(".managed-sidebar button[aria-label='Approve']").click();
		cy.contains(".modal:visible button", /^Approve$/).click();
		cy.wait("@vote").its("response.statusCode").should("eq", 200);
		cy.contains(".paperless-card", title).should("not.exist");
		cy.location("pathname").should("eq", "/app/document-management-console");
	});
});
