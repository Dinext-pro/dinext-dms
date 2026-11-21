import { login, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const reviewer = Cypress.env("dmsApprovalReviewer") || "localhost-dms-reviewer1@example.test";

function openRevision(document) {
	visitDesk(consolePath + "?" + new URLSearchParams({ document }));
	cy.get("#dms-console-revision option:checked").should("contain.text", "Pending Approval");
}

function approvalButton(label) {
	return cy.contains('.paperless-sidebar button[data-action^="vote-"]', new RegExp(`^${label}$`));
}

describe("Voting from the DMS sidebar", () => {
	beforeEach(() => {
		login(reviewer);
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("vote");
	});

	it("submits an approval and removes the action without leaving the console", () => {
		openRevision(Cypress.env("dmsSidebarApprove"));
		approvalButton("Approve").click();
		cy.contains(".modal:visible button", /^Approve$/).click();
		cy.wait("@vote").its("response").should(({ statusCode, body }) => {
			expect(statusCode, body?.exc_type || "workflow response").to.equal(200);
		});
		cy.location("pathname").should("eq", consolePath);
		cy.get(".paperless-sidebar button[data-action^='vote-']").should("not.exist");
	});

	it("requires a rejection comment and submits it through Dinext", () => {
		openRevision(Cypress.env("dmsSidebarReject"));
		approvalButton("Reject").click();
		cy.contains(".modal:visible button", /^Reject$/).click();
		cy.get(".modal:visible [data-fieldname='comment'] textarea").should("have.value", "");
		cy.get("@vote.all").should("have.length", 0);
		cy.contains(".modal:visible .modal-title", "Missing Values Required")
			.closest(".modal").find(".btn-modal-close").click();
		cy.get(".modal:visible [data-fieldname='comment'] textarea").type("Synthetic DMS rejection");
		cy.contains(".modal:visible button", /^Reject$/).click();
		cy.wait("@vote").its("response").should(({ statusCode, body }) => {
			expect(statusCode, body?.exc_type || "workflow response").to.equal(200);
		});
		cy.location("pathname").should("eq", consolePath);
		cy.get("#dms-console-revision option:checked").should("contain.text", "Rejected");
		cy.get(".paperless-sidebar button[data-action^='vote-']").should("not.exist");
	});
});
