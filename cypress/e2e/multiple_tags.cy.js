import { loginDeskSession, visitDesk } from "../support/desk";

describe("Select several document tags", () => {
	it("includes documents with either of the selected tags", () => {
		const { tags, documents } = Cypress.env("dmsMultipleTags");
		loginDeskSession("Administrator");
		cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*", (request) => {
			const filters = JSON.parse(new URL(request.url).searchParams.get("filters") || "{}");
			const selected = filters.tags || [];
			if (selected.length === 1 && selected.includes(tags[0])) request.alias = "oneTag";
			if (selected.length === 2 && tags.every(tag => selected.includes(tag))) request.alias = "bothTags";
		});
		visitDesk("/app/document-management-console");
		cy.get(".tags-dropdown-btn").click();
		cy.contains(".tags-dropdown-menu label", tags[0]).find("input").check();
		cy.wait("@oneTag").its("response.body.message.items").should((items) => {
			expect(items.map(row => row.document)).to.deep.equal([documents[0]]);
		});
		cy.contains(".tags-dropdown-menu label", tags[1]).find("input").check();
		cy.wait("@bothTags").its("response.body.message.items").should((items) => {
			expect(items.map(row => row.document)).to.have.members(documents);
		});
		for (const document of documents) {
			cy.contains(".doc-title", document).should("exist");
		}
	});
});
