import { login, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const footer = ".managed-sidebar .sidebar-footer";
const reviewer = Cypress.env("dmsApprovalReviewer") || "localhost-dms-reviewer1@example.test";
const voteButtons = "button[data-action^='vote-']";

function openRevision(document) {
	login(reviewer);
	visitDesk(consolePath + "?" + new URLSearchParams({ document }));
	cy.get("#dms-console-revision option:checked").should("contain.text", "Working Revision");
}

describe("Document sidebar workflow actions", () => {
	it("shows two styled text actions with the three document tools on the right in both themes", () => {
		openRevision(Cypress.env("dmsSidebarApprove"));
		cy.get(footer).find(voteButtons).should("have.length", 2);
		for (const theme of ["light", "dark"]) {
			cy.window().then((win) => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			cy.get(footer).then(($footer) => {
				const win = $footer[0].ownerDocument.defaultView;
				const style = win.frappe.dinext.workflowTransitionStyle;
				for (const [label, state] of [["Approve", "Approved"], ["Reject", "Rejected"]]) {
					cy.wrap($footer).find(`${voteButtons}[aria-label="${label}"]`)
						.should(($button) => expect($button.text().trim()).to.equal(label))
						.find(".dinext-workflow-transition")
						.should("have.attr", "data-workflow-style", style({ next_state: state }));
				}
			});
			cy.get(footer).find(".dms-sidebar-utilities").should(($tools) => {
				const buttons = [...$tools.find("button, a")];
				expect(buttons.map((item) => item.getAttribute("aria-label"))).to.deep.equal([
					"Add Reference", "Copy Link", "Download Original File",
				]);
				expect(buttons.every((item) => !item.textContent.trim())).to.equal(true);
				const bounds = buttons.at(-1).getBoundingClientRect();
				const right = $tools.closest(footer)[0].getBoundingClientRect().right;
				expect(right - bounds.right).to.be.within(0, 20);
			});
		}
	});

	it("puts every transition in a single menu when there are three choices", () => {
		openRevision(Cypress.env("dmsSidebarMultiple"));
		const menu = () => cy.get(footer).contains("button", "Workflow");
		menu().should("have.attr", "aria-expanded", "false");
		cy.get(footer).find(`${voteButtons}:visible`).should("not.exist");
		menu().click().should("have.attr", "aria-expanded", "true");
		cy.get(footer).find(`.dropdown-menu ${voteButtons}`).should(($actions) => {
			expect([...$actions].map((item) => item.getAttribute("aria-label"))).to.have.members([
				"Approve", "Reject", "DMS Escalate Review",
			]);
		});
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("voteFromMenu");
		const escalate = () => cy.get(footer).find(`${voteButtons}[aria-label="DMS Escalate Review"]`);
		escalate().find(".dinext-workflow-transition").should("have.attr", "data-workflow-style", "warning");
		escalate().click();
		cy.wait("@voteFromMenu").its("response.statusCode").should("eq", 200);
		cy.get("#dms-console-revision option:checked").should("contain.text", "DMS Escalated Review");
	});
});
