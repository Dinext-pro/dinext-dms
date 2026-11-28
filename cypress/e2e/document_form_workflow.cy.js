import { visitDesk } from "../support/desk";
import { reviewers, data, commands, drawer, consoleUrl, openNative, compare } from "../support/document_form";

describe("Workflow actions in the native Document form", () => {
	it("records the first vote in the form and leaves the second reviewer's task in the console", () => {
		const {reviewDocument: id, reviewRevision: revision} = data();
		openNative(reviewers[0], id, revision);
		cy.get(commands + ' button[aria-label="Approve"]').click();
		cy.get(commands + ' button[aria-label="Approve"]').should("not.exist");
		visitDesk(consoleUrl(id, revision));
		cy.get("#dms-console-revision option:checked").should("contain.text", "Pending Approval");
		cy.get(drawer + ' button[aria-label="Approve"]').should("not.exist");
		compare(reviewers[1], id, revision);
		cy.get(commands + ' button[aria-label="Approve"]').should("be.visible");
	});

	it("requires a rework comment in the form and shows the resulting decision in the console", () => {
		const {reworkDocument: id, rework: revision} = data();
		openNative(reviewers[0], id, revision);
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("returnToAuthor");
		cy.get(commands + ' button[aria-label="Reject"]').click();
		cy.contains(".modal:visible button", /^Apply$/).should("be.disabled");
		cy.get('.modal:visible [data-fieldname="comment"] textarea').type("DMS-LOCAL-DEMO needs a correction").blur();
		cy.contains(".modal:visible button", /^Apply$/).should("be.enabled").click();
		cy.wait("@returnToAuthor").its("response.statusCode").should("eq", 200);
		visitDesk(consoleUrl(id, revision));
		cy.get("#dms-console-revision option:checked").should("contain.text", "Rejected");
		cy.get(drawer + ' button[data-action^="vote-"]').should("not.exist");
	});
});
