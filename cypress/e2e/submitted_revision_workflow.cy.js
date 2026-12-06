import { loginDeskSession, selectUploadFiles, visitDesk, prepareReviewRequest } from "../support/desk";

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

function startAcknowledgment(revision) {
	button("Request Document Acknowledgment").should("be.visible").click();
	cy.wait("@vote").then(({ response }) => {
		expect(response.statusCode).to.equal(200);
		expect(response.body.message.reference_doctype).to.eq("Dinext Document Revision");
		expect(response.body.message.reference_name).to.eq(revision);
		expect(response.body.message.transitioned).to.eq(true);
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
		startAcknowledgment(directRevision);
		open(reviewers[0], directDocument, directRevision);
		action("Acknowledge Document Revision");
		cy.get(`${picker} option:checked`).should("contain.text", "Pending Acknowledgment");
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
		prepareReviewRequest();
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

	it("offers the start action to the assigned editor before requesting acknowledgment", () => {
		const { ackDocument: document, ackV1: revision } = fixture();
		cy.intercept("GET", "**/api/method/dinext_dms.console.get_revision_actions?*").as("revisionActions");
		open(reviewers[0], document, revision);
		cy.wait("@revisionActions").its("response.body.message").should("deep.equal", []);
		open(editor, document, revision);
		button("Request Document Acknowledgment").should("be.visible");
	});

	it("keeps the old revision readable and routes new acknowledgment only to its successor", () => {
		const { ackDocument: document, ackV1: v1, ackV2: v2, ackTitle: title } = fixture();
		open(editor, document, v1);
		startAcknowledgment(v1);
		open(reviewers[0], document, v1);
		action("Acknowledge Document Revision");
		cy.get(`${picker} option:checked`).should("contain.text", "Pending Acknowledgment");
		for (const reviewer of reviewers) {
			open(reviewer, document, v2);
			action("Approve");
		}
		cy.get(`${picker} option:checked`).should("contain.text", "Effective Revision");

		cy.intercept("GET", "**/api/method/dinext_dms.console.get_revision_actions?*").as("oldRevisionActions");
		open(reviewers[1], document, v1);
		cy.wait("@oldRevisionActions").its("response.body.message").should("deep.equal", []);
		cy.get(`${picker} option:checked`).should("contain.text", "Superseded").and("contain.text", "Pending Acknowledgment");
		cy.location("search").should("include", `revision=${v1}`);
		button("Acknowledge Document Revision").should("not.exist");

		open(editor, document, v2);
		startAcknowledgment(v2);
		loginDeskSession(reviewers[1]);
		visitDesk(path);
		cy.get('.paperless-toolbar button[aria-label="My Tasks"]').click();
		cy.window().then((win) => win.frappe.call("dinext_dms.console.save_saved_view", {
			view_name: `Acknowledgment tasks ${v2}`,
			filters: JSON.stringify({ my_approvals: true, query: title }),
		})).its("message.name").then((name) => {
			visitDesk(path);
			cy.get('.paperless-toolbar select[aria-label="Saved views"]').select(name);
			cy.get('.paperless-toolbar button[aria-label="My Tasks"]').should("have.attr", "aria-pressed", "true");
		});
		cy.contains(".paperless-card", title).find(".doc-action-marker").click();
		cy.get(picker).should("have.value", v2);
		cy.location("search").should("include", `revision=${v2}`);
		action("Acknowledge Document Revision");
	});
});
