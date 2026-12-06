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

	it("keeps the stock and managed chat histories separate through the Desk APIs", () => {
		const doc = Cypress.env("dmsProviders").native;
		const native = "/api/method/document_management.frappe_document_management.page.document_chat.document_chat.";
		const managed = "/api/method/dinext_dms.chat.";
		loginDeskSession("Administrator");
		visitDesk("/app/document-management-console?document=" + encodeURIComponent(doc.document));
		cy.get(".paperless-sidebar:visible").should("contain.text", doc.title);
		cy.window().then(win => {
			const headers = { "X-Frappe-CSRF-Token": win.frappe.csrf_token };
			cy.request({ method: "POST", url: native + "create_session", headers }).then(({ body }) => {
				const nativeSession = body.message.name;
				cy.request({ method: "POST", url: managed + "open_session", headers }).then(({ body: result }) => {
					const managedSession = result.message.session;
					cy.request(native + "list_sessions").its("body.message").should(rows => {
						const sessions = rows.map(row => row.name);
						expect(sessions).to.include(nativeSession);
						expect(sessions).not.to.include(managedSession);
					});
					cy.request(managed + "list_sessions").its("body.message").should(rows => {
						const sessions = rows.map(row => row.name);
						expect(sessions).to.include(managedSession);
						expect(sessions).not.to.include(nativeSession);
					});
					cy.request({ url: native + "get_session", qs: { session: managedSession }, failOnStatusCode: false })
						.its("status").should("eq", 403);
					cy.request({ url: managed + "get_session", qs: { session: nativeSession }, failOnStatusCode: false })
						.its("status").should("eq", 403);
				});
			});
		});
	});
});
