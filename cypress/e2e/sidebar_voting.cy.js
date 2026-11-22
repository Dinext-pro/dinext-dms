import { login, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const reviewer = Cypress.env("dmsApprovalReviewer") || "localhost-dms-reviewer1@example.test";

function openRevision(document) {
	visitDesk(consolePath + "?" + new URLSearchParams({ document }));
	cy.get("#dms-console-revision option:checked").should("contain.text", "Pending Approval");
}

function approvalButton(label) {
	return cy.get(`.paperless-sidebar button[data-action^="vote-"][aria-label="${label}"]`);
}

describe("Voting from the DMS sidebar", () => {
	beforeEach(() => {
		login(reviewer);
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("vote");
	});

	it("submits an approval and removes the action without leaving the console", () => {
		openRevision(Cypress.env("dmsSidebarApprove"));
		approvalButton("Approve").click();
		cy.wait("@vote").should(({ request, response }) => {
			const comment = typeof request.body === "string"
				? new URLSearchParams(request.body).get("comment") : request.body.comment;
			expect(comment || "").to.equal("");
			expect(response.statusCode, response.body?.exc_type || "workflow response").to.equal(200);
		});
		cy.get(".modal:visible [data-fieldname='comment']").should("not.exist");
		cy.location("pathname").should("eq", consolePath);
		cy.get(".paperless-sidebar button[data-action^='vote-']").should("not.exist");
	});

	it("requires a rejection comment and submits it through Dinext", () => {
		openRevision(Cypress.env("dmsSidebarReject"));
		approvalButton("Reject").click();
		const comment = ".modal:visible [data-fieldname='comment'] textarea";
		const apply = () => cy.contains(".modal:visible button", /^Apply$/);
		cy.contains(".modal:visible .modal-title", "Comment required for");
		apply().should("be.disabled");
		cy.get(comment).type("   ");
		apply().should("be.disabled");
		cy.get("@vote.all").should("have.length", 0);
		cy.get(comment).clear();
		cy.get(comment).type("Synthetic DMS rejection");
		cy.get(comment).blur();
		apply().should("be.enabled");
		apply().click();
		cy.wait("@vote").should(({ request, response }) => {
			const submitted = typeof request.body === "string"
				? new URLSearchParams(request.body).get("comment") : request.body.comment;
			expect(submitted).to.equal("Synthetic DMS rejection");
			expect(response.statusCode, response.body?.exc_type || "workflow response").to.equal(200);
		});
		cy.location("pathname").should("eq", consolePath);
		cy.get("#dms-console-revision option:checked").should("contain.text", "Rejected");
		cy.get(".paperless-sidebar button[data-action^='vote-']").should("not.exist");
	});
});
