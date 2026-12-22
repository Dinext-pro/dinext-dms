import { loginDeskSession } from "../support/desk";

describe("Document Management app launcher", () => {
	it("opens Document Management Console from the apps page", () => {
		loginDeskSession("Administrator");
		cy.visit("/apps");
		cy.get('.app-logo[app-name="document_management"]')
			.should("have.length", 1)
			.should((tile) => {
				expect(tile).to.have.attr("app-route", "/app/document-management-console");
			})
			.click();
		cy.location("pathname").should("eq", "/app/document-management-console");
		cy.get(".paperless-toolbar .search-box input").should("be.visible");
	});
});
