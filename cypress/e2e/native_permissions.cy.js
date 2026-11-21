import { login, visitDesk } from "../support/desk";

const type = "Dinext Document Revision";
const api = "/api/method/";
const consolePath = "/app/document-management-console";
const reviewer = Cypress.env("dmsApprovalReviewer") || "localhost-dms-reviewer1@example.test";
const outsider = Cypress.env("nonDmsActor") || "dms-no-role@example.test";
const fixture = Cypress.env("dmsNativePermissions");

function searchRevision() {
	return cy.request({
		url: api + "frappe.desk.search.search_link",
		qs: { doctype: type, txt: fixture.revision, ignore_user_permissions: true },
	});
}

describe("Native DMS permissions", () => {
	it("opens an assigned revision and its original with the current user's rights", () => {
		login(reviewer);
		visitDesk(consolePath);
		cy.get(".paperless-toolbar .search-box input").type(fixture.title);
		cy.contains(".paperless-card", fixture.title).find(".doc-action-marker").click();
		cy.get("#dms-console-revision option:checked").should("have.value", fixture.revision);
		searchRevision().its("body.message").should((rows) => {
			expect(rows.map((row) => row.value)).to.include(fixture.revision);
		});
		cy.request({
			url: api + "frappe.client.validate_link",
			qs: { doctype: type, docname: fixture.revision, fields: JSON.stringify(["title"]) },
		}).its("body.message.name").should("eq", fixture.revision);

		cy.get('.paperless-sidebar a[aria-label="Download Original File"]').invoke("attr", "href").then((url) => {
			cy.request({ url, encoding: "base64" }).then(({ body }) => {
				cy.window().then(async (win) => {
					const bytes = Uint8Array.from(atob(body), (value) => value.charCodeAt(0));
					const digest = await win.crypto.subtle.digest("SHA-256", bytes);
					const sha256 = [...new Uint8Array(digest)].map((value) => value.toString(16).padStart(2, "0")).join("");
					expect(sha256).to.equal(fixture.sha256);
				});
			});
		});
		cy.request({
			url: api + "dinext_dms.api.read_revision",
			qs: { revision: fixture.previewRevision, representation: "preview" },
			encoding: "binary",
		}).then(({ headers, body }) => {
			expect(headers["content-type"]).to.include("application/pdf");
			expect(body).to.match(/^%PDF-/);
		});
		cy.screenshot("accessible-revision");
	});

	it("withholds revision metadata and file contents from a different user", () => {
		login(outsider);
		visitDesk(consolePath);
		cy.get(".paperless-toolbar .search-box input").type(fixture.title);
		cy.contains(".paperless-card", fixture.title).should("not.exist");
		searchRevision().its("body.message").should("deep.equal", []);
		for (const [method, query] of [
			["frappe.client.validate_link", { doctype: type, docname: fixture.revision }],
			["frappe.desk.search.get_link_title", { doctype: type, docname: fixture.revision }],
			["dinext_dms.api.read_revision", { revision: fixture.revision, representation: "original" }],
		]) {
			cy.request({ url: api + method, qs: query, failOnStatusCode: false }).then(({ body, status }) => {
				expect([403, 404]).to.include(status);
				expect(body.message).to.be.undefined;
			});
		}
		for (const url of [
			"/api/resource/File/" + encodeURIComponent(fixture.originalFile),
			fixture.originalUrl,
			api + "dinext_dms.api.read_revision?" + new URLSearchParams({
				revision: fixture.previewRevision, representation: "preview",
			}),
		]) {
			cy.request({ url, failOnStatusCode: false }).its("status").should("be.oneOf", [403, 404]);
		}
		cy.screenshot("restricted-catalog");
	});
});
