import { loginDeskSession, visitDesk } from "../support/desk";

describe("Installed Document providers", () => {
	for (const type of ["managed", "native"]) {
		it(`opens the ${type} Document from the Desk list route`, () => {
			const doc = Cypress.env("dmsProviders")[type];
			loginDeskSession("Administrator");
			visitDesk("/app/document/" + encodeURIComponent(doc.document));
			cy.location("pathname").should("eq", "/app/document-management-console");
			cy.location("search").should("include", "document=" + doc.document);
			cy.get(".paperless-sidebar:visible").should("contain.text", doc.title);
			if (type === "managed") {
				cy.get("#dms-console-revision option").should("have.length.at.least", 1);
			} else {
				cy.get(".paperless-sidebar").should("contain.text", "Upload New Version");
			}
		});
	}
});
