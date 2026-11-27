import { expandDesktopSearch, login, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const queueLabel = Cypress.env("dmsPersonalQueueLabel") || "My Approvals";
const button = '.paperless-toolbar button[aria-label="' + queueLabel + '"]';
const savedView = ".saved-view-box select";
const title = Cypress.env("dmsApprovalTitle") || "DMS Local Demo Controlled Document";
const reviewer = Cypress.env("dmsApprovalReviewer") || "localhost-dms-reviewer1@example.test";

describe("My Approvals in the document console", () => {
	it("filters in place, opens the assigned revision and restores the filter from a named view", () => {
		login(reviewer);
		visitDesk(consolePath);
		cy.get(button).should("have.attr", "aria-pressed", "false");
		cy.get(".tags-dropdown-container").should(($tags) => {
			const next = $tags[0].nextElementSibling;
			expect(next?.getAttribute("aria-label"), "next control after tags").to.equal(queueLabel);
		});
		cy.get(button).should(($button) => expect($button.text().trim()).to.equal("")).click();
		cy.location("pathname").should("eq", consolePath);
		cy.get(button).should("have.attr", "aria-pressed", "true");
		cy.get(".paperless-toolbar .search-box input").type(title);
		cy.get(".paperless-card").should("have.length", 1).and("contain.text", title).click();
		cy.get("#dms-console-revision option:checked").should("contain.text", "Pending Approval");

		const name = "My approvals " + Date.now();
		cy.intercept("POST", "**/api/method/dinext_dms.console.save_saved_view").as("saveView");
		expandDesktopSearch();
		cy.get('.saved-view-box button[title="Save current view"]').click();
		cy.get('.modal:visible [data-fieldname="view_name"] input').type(name);
		cy.contains(".modal:visible button", "Submit").click();
		cy.wait("@saveView").its("response.statusCode").should("eq", 200);
		cy.get(savedView).should("contain.text", name);

		visitDesk(consolePath);
		cy.get(savedView).select(name);
		cy.get(button).should("have.attr", "aria-pressed", "true");
		cy.get(".paperless-toolbar .search-box input").should("have.value", title);
		cy.get(".paperless-card").should("have.length", 1).and("contain.text", title);
		cy.get(button).click().should("have.attr", "aria-pressed", "false");
		cy.location("pathname").should("eq", consolePath);
		cy.get('.saved-view-box button[title="Delete saved view"]').click();
		cy.contains(".modal:visible button", "Yes").click();
		cy.get(savedView).should("not.contain.text", name);
	});
});
