import { loginDeskSession, selectUploadFiles, visitDesk } from "../support/desk";

const path = "/app/document-management-console";
const editor = "dms-editor@example.test";
const reviewers = ["dms-reviewer-1@example.test", "dms-reviewer-2@example.test"];
const picker = "#dms-console-revision";
const fixture = () => Cypress.env("dmsRevisionWorkflow");
const button = (label) => cy.get(`.paperless-sidebar button[data-action^="vote-"][aria-label="${label}"]`);

function open(user, document, revision) {
	loginDeskSession(user);
	cy.intercept({ method: "GET", pathname: "/api/method/dinext_dms.console.open_document", times: 1 }).as("detail");
	visitDesk(`${path}?${new URLSearchParams({ document, revision })}`);
	cy.window().its("frappe.session.user").should("eq", user);
	cy.wait("@detail").then(({ response }) => {
		expect(response.statusCode, response.body?.exc_type || "revision detail response").to.equal(200);
	});
	cy.get(picker).should("have.value", revision);
}

function startAcknowledgment() {
	cy.intercept("POST", "**/api/method/dinext_dms.acknowledgment.start").as("startAcknowledgment");
	cy.get('.paperless-sidebar button[data-action="acknowledgment"]').should("be.visible").click();
	return cy.wait("@startAcknowledgment").then(({ response }) => {
		expect(response.statusCode).to.equal(200);
		return response.body.message.name;
	});
}

function action(label) {
	button(label).click();
	cy.wait("@vote").then(({ response }) => {
		expect(response.statusCode, response.body?.exc_type || label).to.equal(200);
		expect(response.body.message?.round_status, `${label} round`).not.to.equal("Conflicted");
	});
}

describe("Submitted revision workflows in the DMS sidebar", () => {
	beforeEach(() => {
		expect(fixture(), "seed_revision_workflow_scenarios output").to.be.an("object");
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("vote");
	});

	it("submits directly with Frappe Submit and starts acknowledgment on that revision", () => {
		const { directDocument, directRevision } = fixture();
		open(editor, directDocument, directRevision);
		cy.intercept("POST", "**/api/method/dinext_dms.api.submit_revision").as("submitRevision");
		cy.get('.paperless-sidebar button[data-action="submit"]').should("be.visible").click();
		cy.wait("@submitRevision").then(({ response }) => {
			expect(response.statusCode).to.equal(200);
			expect(response.body.message.state).to.equal("Submitted");
		});
		cy.get(`${picker} option:checked`).should("contain.text", "Submitted").and("contain.text", "Effective Revision");
		startAcknowledgment();
		open(reviewers[0], directDocument, directRevision);
		action("Acknowledge Document Revision");
		open(reviewers[1], directDocument, directRevision);
		action("Acknowledge Document Revision");
		cy.get(`${picker} option:checked`).should("contain.text", "Acknowledgment Completed");
	});

	it("publishes after both votes and requires a comment for rework", () => {
		const { decision, decisionDocument, rework, reworkDocument } = fixture();
		open(reviewers[0], decisionDocument, decision);
		action("Approve");
		cy.get(`${picker} option:checked`).should("contain.text", "Pending Approval");
		open(reviewers[1], decisionDocument, decision);
		action("Approve");
		cy.get(`${picker} option:checked`).should("contain.text", "Approved").and("contain.text", "Effective Revision");
		open(reviewers[0], reworkDocument, rework);
		button("Reject").click();
		cy.contains(".modal:visible button", /^Apply$/).should("be.disabled");
		cy.get(".modal:visible [data-fieldname='comment'] textarea").type("Update the synthetic draft").blur();
		cy.contains(".modal:visible button", /^Apply$/).click();
		cy.wait("@vote").its("response.statusCode").should("eq", 200);
		cy.get(`${picker} option:checked`).should("contain.text", "Rejected");
		open(editor, reworkDocument, rework);
		cy.get('.paperless-sidebar button[data-action="new-revision"]').click();
		selectUploadFiles({
			contents: Cypress.Buffer.from("Synthetic replacement after rework"),
			fileName: "reworked.txt",
		});
		cy.get(`${picker} option:checked`).should("contain.text", "Revision 2").and("contain.text", "Draft");
		const requestReview = '.paperless-sidebar button[data-action="review"]';
		cy.get(requestReview).should("be.visible");
		cy.get('.paperless-sidebar [data-action="edit"]').click();
		cy.get(requestReview).should("not.exist");
		cy.get('.paperless-sidebar [data-action="cancel-edit"]').click();
		cy.get(requestReview).should("be.visible").click();
		cy.get(`${picker} option:checked`).should("contain.text", "Revision 2").and("contain.text", "Pending Approval");
		cy.get(picker).invoke("val").then((successor) => {
			for (const reviewer of reviewers) {
				open(reviewer, reworkDocument, successor);
				action("Approve");
			}
			cy.get(`${picker} option:checked`).should("contain.text", "Approved").and("contain.text", "Effective Revision");
		});
	});

	it("explains an unassignable starting transition and offers it to the assigned editor", () => {
		const { ackDocument: document, ackV1: revision } = fixture();
		const start = '.paperless-sidebar button[data-action="acknowledgment"]';
		open("Administrator", document, revision);
		cy.get(start).should("not.exist");
		cy.window().then(win => {
			const reason = win.__("You cannot receive a task for the starting action of this acknowledgment Workflow.");
			cy.get(".paperless-sidebar [data-dms-workflow-error]").should("be.visible").and("contain.text", reason);
		});
		open(editor, document, revision);
		cy.get(start).should("be.visible");
		cy.get(".paperless-sidebar [data-dms-workflow-error]").should("not.exist");
	});

	it("keeps acknowledgment actionable on a superseded revision", () => {
		const { ackDocument: document, ackV1: v1, ackV2: v2, ackTitle: title } = fixture();
		open(reviewers[0], document, v1);
		button("Acknowledge Document Revision").should("not.exist");
		open(editor, document, v1);
		startAcknowledgment().as("originalAcknowledgment");
		for (const reviewer of reviewers) {
			open(reviewer, document, v2);
			action("Approve");
		}
		cy.get(`${picker} option:checked`).should("contain.text", "Effective Revision");
		open(editor, document, v2);
		startAcknowledgment();

		loginDeskSession(reviewers[0]);
		visitDesk(path);
		cy.get('.paperless-toolbar button[aria-label="My Tasks"]').click();
		cy.window().then((win) => win.frappe.call("dinext_dms.console.save_saved_view", {
			view_name: `Acknowledgment tasks ${v1}`,
			filters: JSON.stringify({ my_approvals: true, query: title }),
		})).its("message.name").then((name) => {
			visitDesk(path);
			cy.get('.paperless-toolbar select[aria-label="Saved views"]').select(name);
			cy.get('.paperless-toolbar button[aria-label="My Tasks"]').should("have.attr", "aria-pressed", "true");
		});
		cy.contains(".paperless-card", title).find(".doc-action-marker").click();
		cy.get(".modal:visible [data-fieldname='revision'] select").select(v1);
		cy.contains(".modal:visible button", /^Open$/).click();
		cy.get(picker).should("have.value", v1);
		cy.get(`${picker} option:checked`).should("contain.text", "Superseded");
		cy.location("search").should("include", `revision=${v1}`);
		cy.get("@originalAcknowledgment").then((source) => {
			visitDesk(`/app/dinext-document-acknowledgment/${source}`);
		});
		cy.location("pathname").should("eq", path);
		cy.location("search").should("include", `revision=${v1}`);
		cy.get(picker).should("have.value", v1);
		action("Acknowledge Document Revision");
		open(reviewers[1], document, v1);
		action("Acknowledge Document Revision");
		cy.get(picker).should("have.value", v1);
		cy.get(`${picker} option:checked`).should("contain.text", "Acknowledgment Completed");
		cy.location("search").should("include", `revision=${v1}`);
		cy.get(`${picker} option`).filter((_, entry) => entry.value === v2).should("contain.text", "Effective Revision");
		button("Acknowledge Document Revision").should("not.exist");
	});
});
