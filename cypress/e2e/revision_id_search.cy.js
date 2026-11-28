import { login, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const input = ".paperless-toolbar .search-box input";
const sidebar = ".managed-sidebar";
const picker = "#dms-console-revision";

function openConsole(user) {
	login(user);
	visitDesk(consolePath);
	cy.window().its("frappe.session.user").should("eq", user);
}

function search(query, method = "list_documents") {
	cy.intercept("GET", "**/api/method/dinext_dms.console." + method + "*", (request) => {
		if (JSON.parse(request.query.filters).query === query) request.alias = "revisionQuery";
	});
	cy.get(input).clear().type(query, { delay: 0, parseSpecialCharSequences: false });
	return cy.wait("@revisionQuery").then(({ response }) => {
		expect(response.statusCode).to.eq(200);
		return response.body.message.items;
	});
}

function showsRevision(document, revision) {
	cy.get(picker).should("have.value", revision);
	cy.location("search").should((query) => {
		const params = new URLSearchParams(query);
		expect(params.get("document")).to.eq(document);
		expect(params.get("revision")).to.eq(revision);
	});
	cy.get(sidebar + " a[aria-label='Download Original File']").should(($link) => {
		expect(new URL($link[0].href).searchParams.get("revision")).to.eq(revision);
	});
}

describe("Exact revision ID in the Dinext console", () => {
	for (const mode of ["text", "semantic"]) {
		it("opens a historical revision directly from " + mode + " search", () => {
			const { document, v1, v2 } = Cypress.env("dmsRevisionWorkflow");
			openConsole("dms-reviewer-1@example.test");
			if (mode === "semantic") cy.get("[data-dms-tool=semantic]").click();
			search(v1.toUpperCase(), mode === "semantic" ? "semantic_documents" : "list_documents")
				.should((items) => {
					expect(items.map((item) => [item.document, item.name])).to.deep.eq([[document, v1]]);
				});
			showsRevision(document, v1);
			cy.get(picker + " option").filter((_, el) => el.value === v2).should("contain.text", "Effective Revision");
			cy.get(sidebar + " .btn-close-sidebar").click();
			cy.get(sidebar).should("not.exist");
			cy.intercept("GET", "**/api/method/dinext_dms.console." +
				(mode === "semantic" ? "semantic_documents" : "list_documents") + "*").as("refresh");
			cy.get(".paperless-toolbar > .btn-refresh").filter(":has(.fa-refresh)").click();
			cy.wait("@refresh");
			cy.get(sidebar).should("not.exist");
			cy.get(".doc-title:visible").first().click();
			showsRevision(document, v1);
			cy.reload();
			showsRevision(document, v1);
		});
	}

	it("keeps a card ID as a list search and ignores an older revision response", () => {
		const { document, v1, v2 } = Cypress.env("dmsRevisionWorkflow");
		openConsole("dms-reviewer-1@example.test");
		search(document).should((items) => expect(items.map((item) => item.name)).to.deep.eq([v2]));
		cy.get(sidebar).should("not.exist");

		let waiting = false;
		let release;
		const gate = new Cypress.Promise((resolve) => { release = resolve; });
		cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*", (request) => {
			if (JSON.parse(request.query.filters).query !== v1) return;
			request.alias = "delayedRevision";
			request.continue(() => {
				waiting = true;
				return gate;
			});
		});
		cy.get(input).clear().type(v1, { delay: 0 });
		cy.wrap(null).should(() => expect(waiting, "historical revision response received").to.be.true);
		search(v2);
		showsRevision(document, v2);
		cy.then(() => release());
		cy.wait("@delayedRevision");
		showsRevision(document, v2);
	});

	it("opens an accessible draft and clears it on mobile when the query changes", () => {
		const { shortDocument, working, effective } = Cypress.env("dmsSidebarHeader");
		cy.viewport(390, 844);
		openConsole("dms-editor@example.test");
		search(working).should((items) => expect(items.map((item) => item.name)).to.deep.eq([working]));
		showsRevision(shortDocument, working);
		search(effective).should((items) => expect(items.map((item) => item.name)).to.deep.eq([effective]));
		showsRevision(shortDocument, effective);
	});

	it("keeps a reader's inaccessible draft out of the list and the sidebar", () => {
		const { shortDocument, working, effective } = Cypress.env("dmsSidebarHeader");
		openConsole("dms-reader@example.test");
		search(effective);
		showsRevision(shortDocument, effective);
		search(working).should("be.empty");
		cy.get(".dms-copy-revision-id").should("not.exist");
		cy.get(sidebar).should("not.exist");
		cy.location("search").should("not.contain", "revision=");
	});
});
