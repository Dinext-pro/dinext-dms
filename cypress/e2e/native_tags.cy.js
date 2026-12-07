import { expandDesktopSearch, loginDeskSession, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const picker = "#dms-console-revision";
const details = '.managed-sidebar [role="tab"][data-fieldname="tab_details"]';
const tagPanel = ".managed-sidebar .dms-sidebar-tags";

function editTag(tag) {
	cy.get('.managed-sidebar [data-action="edit-tags"]').click();
	cy.get('.modal.show .multiselect-list > [data-toggle="dropdown"]').click();
	cy.contains(".modal.show .selectable-item", tag).click();
	cy.get(".modal.show .modal-header").click();
	cy.contains(".modal.show .modal-footer button", /^Save$/).click();
	cy.wait("@updateTags").its("response.statusCode").should("eq", 200);
	cy.get(".modal.show").should("not.exist");
}

describe("Tags on managed Documents", () => {
	it("adds and removes a shared tag while filtering and opening another revision", () => {
		const { document } = Cypress.env("dmsSearchToolbar");
		const { pdf, text, effective, tags: [tag] } = Cypress.env("dmsGridThumbnails");
		const { working } = Cypress.env("dmsSidebarHeader");

		loginDeskSession("Administrator");
		cy.intercept("POST", "**/api/method/dinext_dms.console.update_tags").as("updateTags");
		visitDesk(consolePath + "?" + new URLSearchParams({ document, revision: effective }));
		cy.get(picker).should("have.value", effective);
		editTag(tag);
		cy.get(details).click();
		cy.get(tagPanel).should("contain.text", tag);

		cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*", (request) => {
			const { tags } = JSON.parse(request.query.filters || "{}");
			if (tags?.includes(tag)) request.alias = "taggedDocuments";
		});
		expandDesktopSearch();
		cy.get(".tags-dropdown-btn").click();
		cy.contains(".tags-dropdown-menu label", tag).find("input").check();
		cy.wait("@taggedDocuments").its("response.body.message.items").should(items => {
			expect(items.map(row => row.title)).to.have.members([pdf, text]);
		});
		cy.get(".paperless-toolbar .search-box input").click().blur();
		cy.contains(".paperless-card", pdf).click();
		cy.get(picker).should("have.value", effective).select(working).should("have.value", working);
		cy.get(details).click();
		cy.get(tagPanel).should("contain.text", tag);
		editTag(tag);
		cy.get(picker).should("have.value", working);
		cy.get(".paperless-grid").should("contain.text", text).and("not.contain.text", pdf);
	});
});
