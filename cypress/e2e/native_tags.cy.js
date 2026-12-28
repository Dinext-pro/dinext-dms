import { expandDesktopSearch, loginDeskSession, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const picker = "#dms-console-revision";
const details = '.managed-sidebar [role="tab"][data-fieldname="tab_details"]';
const tagPanel = ".managed-sidebar .dms-sidebar-tags";
const tagEditor = '.managed-sidebar [data-action="edit-tags"]';

function editTag(tag) {
	cy.get(tagEditor).click();
	cy.get('.modal.show .multiselect-list > [data-toggle="dropdown"]').click();
	cy.contains(".modal.show .selectable-item", tag).click();
	cy.get(".modal.show .modal-header").click();
	cy.contains(".modal.show .modal-footer button", /^Save$/).click();
	cy.wait("@updateTags").its("response.statusCode").should("eq", 200);
	cy.get(".modal.show").should("not.exist");
}

describe("Tags on managed Documents", () => {
	it("edits and filters the selected revision independently", () => {
		const { document } = Cypress.env("dmsSearchToolbar");
		const { pdf, text, effective, tags: [tag] } = Cypress.env("dmsGridThumbnails");
		const { working } = Cypress.env("dmsSidebarHeader");

		loginDeskSession("Administrator");
		let releaseOptions;
		const optionsGate = new Cypress.Promise(resolve => { releaseOptions = resolve; });
		cy.intercept({ method: "GET", pathname: "/api/method/dinext_dms.console.options", times: 1 }, request => {
			request.continue(() => optionsGate);
		}).as("tagOptions");
		cy.intercept("POST", "**/api/method/dinext_dms.console.update_tags").as("updateTags");
		visitDesk(consolePath + "?" + new URLSearchParams({ document, revision: effective }));
		cy.get(picker).should("have.value", effective);
		cy.get(tagEditor).should("not.exist");
		cy.then(releaseOptions);
		cy.wait("@tagOptions").its("response.statusCode").should("eq", 200);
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
		cy.get(tagPanel).should("not.contain.text", tag);
		editTag(tag);
		cy.get(tagPanel).should("contain.text", tag);
		editTag(tag);
		cy.get(picker).should("have.value", working);
		cy.get(tagPanel).should("not.contain.text", tag);
		cy.get(picker).select(effective).should("have.value", effective);
		cy.get(tagPanel).should("contain.text", tag);
		editTag(tag);
		cy.get(picker).should("have.value", effective);
		cy.get(".paperless-grid").should("contain.text", text).and("not.contain.text", pdf);
	});

	it("shows a tag produced from the configured text rule before publication", () => {
		const { document, revision, tag } = Cypress.env("dmsDraftTagging");
		loginDeskSession("Administrator");
		visitDesk(docLink(document, revision));
		cy.get(picker).should("have.value", revision).find("option:selected").should("contain.text", "Draft");
		cy.get(details).click();
		cy.get(tagPanel).should("contain.text", tag);
	});

	it("keeps a draft tag out of the reader's filtered catalog", () => {
		const { document, revision, effective, tag } = Cypress.env("dmsDraftTagging");
		loginDeskSession("dms-reader@example.test");
		cy.request({ url: "/api/method/dinext_dms.console.open_document", qs: { document, revision, sidebar: 1 },
			failOnStatusCode: false }).its("status").should("be.within", 400, 499);
		cy.request({ url: "/api/method/dinext_dms.console.list_documents",
			qs: { filters: JSON.stringify({ tags: [tag], scope: "catalog" }) } })
			.its("body.message.items").should("be.empty");
		visitDesk(docLink(document, effective));
		cy.get(picker).should("have.value", effective);
	});
});

function docLink(document, revision) {
	return consolePath + "?" + new URLSearchParams({ document, revision });
}
