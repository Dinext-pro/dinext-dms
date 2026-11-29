import { login, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const voteButtons = ".managed-sidebar button[data-action^='vote-']";

function openAssignment(title) {
	visitDesk(consolePath);
	cy.get(".paperless-toolbar .search-box input").clear().type(title);
	const card = () => cy.contains(".paperless-card", title);
	card().click();
	cy.get("#dms-console-revision option:checked").should("contain.text", "Revision 1");
	card().find(".doc-action-marker").click();
	cy.get("#dms-console-revision option:checked").should("contain.text", "Revision 2")
		.and("contain.text", "Pending Approval");
}

describe("DMS voting after a Desk user switch", () => {
	it("uses the effective approver's actions and votes from the sidebar", () => {
		const title = Cypress.env("dmsDelegateTitle");
		const reviewer = Cypress.env("dmsApprovalReviewer");
		const reviewerLabel = Cypress.env("dmsDelegateReviewerLabel");
		const document = Cypress.env("dmsDelegateDocument");
		const revision = Cypress.env("dmsDelegateRevision");
		const open = () => {
			if (!document || !revision) return openAssignment(title);
			visitDesk(consolePath + "?" + new URLSearchParams({ document, revision }));
			cy.get("#dms-console-revision").should("have.value", revision);
		};
		let directActions;
		const actionLabels = ($buttons) => [...$buttons].map((button) => button.getAttribute("aria-label"));

		login(reviewer);
		open();
		cy.get(voteButtons).then(($buttons) => {
			directActions = actionLabels($buttons);
			expect(directActions).to.include.members(["Approve", "Reject"]);
		});

		login("Administrator");
		visitDesk("/app/dinext");
		cy.intercept("POST", "**/api/method/frappe.core.doctype.user.user.impersonate").as("switchUser");
		cy.get(".delegation-menu button[data-toggle='dropdown']").click();
		cy.contains(".delegation-menu .dropdown-item", reviewerLabel).click();
		cy.get(".modal:visible [data-fieldname='reason'] textarea").type("Synthetic DMS acceptance");
		cy.contains(".modal:visible button", /^Continue$/).click();
		cy.wait("@switchUser").its("response.statusCode").should("eq", 200);
		cy.window().should((win) => expect(win.frappe?.session?.user).to.equal(reviewer));

		open();
		cy.get(voteButtons).should(($buttons) => expect(actionLabels($buttons)).to.deep.equal(directActions));
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("vote");
		cy.get(".managed-sidebar button[aria-label='Approve']").click();
		cy.wait("@vote").its("response.statusCode").should("eq", 200);
		if (document && revision) {
			cy.get(voteButtons).should("not.exist");
			cy.location("search").should("include", `revision=${revision}`);
		} else {
			cy.contains(".paperless-card", title).find(".doc-action-marker").should("not.exist");
		}
		cy.location("pathname").should("eq", consolePath);
	});
});
