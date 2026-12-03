import { expandDesktopSearch, loginDeskSession, visitDesk } from "../support/desk";

const path = "/app/document-management-console";
const reader = "dms-reader@example.test";
const reviewer = "dms-reviewer-1@example.test";
const picker = "#dms-console-revision";
const voteButton = (label) => cy.get(`.paperless-sidebar button[data-action^="vote-"][aria-label="${label}"]`);

function openAssigned(user, fixture) {
	loginDeskSession(user);
	visitDesk(path);
	expandDesktopSearch();
	cy.get(".paperless-toolbar .search-box input").clear().type(fixture.document);
	cy.contains(".paperless-card", fixture.title).find(".doc-action-marker").click();
	cy.get(picker).should("have.value", fixture.revision);
	cy.location("search").should("include", `revision=${fixture.revision}`);
}

function recordReading() {
	voteButton("Record reading").click();
	cy.contains(".modal:visible button", /^Apply$/).should("be.disabled");
	cy.get(".modal:visible [data-fieldname='comment'] textarea").type("Policy read").blur();
	cy.contains(".modal:visible button", /^Apply$/).click();
	cy.wait("@noticeVote").its("response.statusCode").should("eq", 200);
}

describe("Configured acknowledgment in the Documents console", () => {
	it("opens the assigned revision, collects both reading confirmations and completes the training stage", () => {
		const fixture = Cypress.env("dmsConfiguredAcknowledgment");
		expect(fixture, "seed_configured_acknowledgment output").to.be.an("object");
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("noticeVote");
		openAssigned(reader, fixture);
		recordReading();
		cy.get(`${picker} option:checked`).should("contain.text", "Read the policy");
		voteButton("Record reading").should("not.exist");

		openAssigned(reviewer, fixture);
		recordReading();
		cy.get(`${picker} option:checked`).should("contain.text", "Confirm training");
		voteButton("Record training").should("not.exist");

		openAssigned(reader, fixture);
		voteButton("Record training").click();
		cy.wait("@noticeVote").its("response.statusCode").should("eq", 200);
		cy.get(`${picker} option:checked`).should("contain.text", "Acknowledgment Completed");
		voteButton("Record training").should("not.exist");
	});
});
