import { loginDeskSession, visitDesk } from "../support/desk";

const dialog = ".dinext-workflow-diagram-dialog:visible";
const escalation = "DMS Escalated Review";
const node = (name) => `.dinext-diagram-node[data-state="${name}"]`;

function state(name) {
	return cy.get(dialog).find(node(name));
}

function openDiagram(revision, current) {
	visitDesk(`/app/dinext-document-revision/${encodeURIComponent(revision)}`);
	cy.window().its("cur_frm.doc.name").should("eq", revision);
	cy.get(".dinext-pending-approvers .dinext-workflow-help:visible").first().click();
	state(current).should("be.visible").and("have.attr", "data-current", "true");
	state("Draft").should("be.visible").and("have.attr", "data-visited", "true");
	state("Rejected").should("not.exist");
	state("Withdrawn").should("not.exist");
}

describe("DMS revision workflow diagram", () => {
	it("shows an optional escalation after the sidebar vote and keeps the visited draft", () => {
		const fixture = Cypress.env("dmsWorkflowDiagram");
		expect(fixture, "workflow diagram fixture").to.include.keys("document", "revision", "reviewer");
		const { document, revision, reviewer } = fixture;

		loginDeskSession(reviewer);
		openDiagram(revision, "Pending Approval");
		state(escalation).should("not.exist");

		visitDesk(`/app/document-management-console?${new URLSearchParams({ document, revision })}`);
		cy.get("#dms-console-revision").should("have.value", revision);
		cy.get(".dms-sidebar-workflow .dropdown-toggle").click();
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("escalate");
		cy.get('.dms-sidebar-workflow button[data-action^="vote-"][aria-label="DMS Escalate Review"]').click();
		cy.wait("@escalate").its("response.statusCode").should("eq", 200);
		cy.get("#dms-console-revision option:checked").should("contain.text", escalation);

		openDiagram(revision, escalation);
		state("Pending Approval").should("be.visible").and("have.attr", "data-visited", "true");
		cy.get(dialog).should(($dialog) => {
			const [from] = $dialog.find(node(escalation));
			const [to] = $dialog.find(node("Approved"));
			expect(from, escalation).to.exist;
			expect(to, "Approved").to.exist;
			expect(to.getBoundingClientRect().left, "Approved position").to.be.greaterThan(from.getBoundingClientRect().left);

			const label = (element) => element.querySelector(".dinext-diagram-node-label").textContent;
			const title = `${label(from)} → ${label(to)}`;
			const arrow = [...$dialog.find(".dinext-diagram-edge")]
				.find((path) => path.querySelector("title")?.textContent === title);
			expect(arrow, title).to.exist;
			expect(arrow.classList.contains("dinext-diagram-edge-return"), title).to.equal(false);
		});
	});
});
