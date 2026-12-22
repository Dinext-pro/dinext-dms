import { expandDesktopSearch, loginDeskSession, searchDeskDocuments, visitDesk } from "../support/desk";
import { consoleUrl, picker } from "../support/document_form";

const sidebar = ".managed-sidebar";
const details = sidebar + ' [role="tab"][data-fieldname="tab_details"]';
const dataTab = '[data-fieldname="custom_dinext_data_tab"]';
const author = sidebar + ' .frappe-control[data-fieldname="custom_dinext_revision_author"]';
const desk = ".search-dialog:visible";

describe("Document revision author", () => {
	const fixture = () => Cypress.env("dmsRevisionAuthor");

	it("distinguishes the hidden Data tab from Details", () => {
		loginDeskSession("Administrator");
		visitDesk("/app/document-management-console");
		cy.window().then(win => {
			win.frappe.route_options = { doc_type: "Document" };
			return win.frappe.set_route("Form", "Customize Form");
		});
		cy.window().its("cur_frm.doc.doc_type").should("eq", "Document");
		cy.get('[role="tab"][data-fieldname="form_tab"]').click();
		const tabs = ".form-builder-container .tab-header .tabs > .tab";
		cy.get(tabs).eq(0).should(($tab) => {
			expect($tab.attr("title")).to.equal("custom_dinext_data_tab");
			expect($tab.find("span:not(.hidden-span)").first().text().trim()).to.equal("Data");
		});
		cy.get(tabs).eq(1).should(($tab) => {
			expect($tab.attr("title")).to.equal("tab_details");
			expect($tab.find("span:not(.hidden-span)").first().text().trim()).to.equal("Details");
		});

		visitDesk(consoleUrl(fixture().document, fixture().effective));
		cy.get(details).should("be.visible");
		cy.get(sidebar + " " + dataTab).should("not.be.visible");
	});

	it("shows a read-only name or email for the open revision", () => {
		const data = fixture();
		loginDeskSession("Administrator");
		visitDesk(consoleUrl(data.document, data.effective));
		cy.get(details).click();
		cy.get(author).should("contain.text", data.fullName).find("input:visible").should("not.exist");
		cy.get(picker).select(data.working);
		cy.get(details).click();
		cy.get(author).should("contain.text", data.alternate).find("input:visible").should("not.exist");
	});

	it("finds a document by author and shows its category in each console view", () => {
		const data = fixture();
		loginDeskSession("Administrator");
		visitDesk("/app/document-management-console");
		expandDesktopSearch();
		cy.get('.view-toggles button[title="Grid View"]').click();
		for (const query of [data.fullName, data.author.toUpperCase()]) {
			searchDeskDocuments(query);
			cy.contains(".paperless-card", data.title).find("[data-dms-result-category]")
				.should("be.visible").and("have.text", data.category);
		}
		expandDesktopSearch();
		cy.get('.view-toggles button[title="List Cards"]').click();
		cy.contains(".paperless-large-card", data.title).find(".doc-meta-row")
			.should("contain.text", data.category);
		expandDesktopSearch();
		cy.get('.view-toggles button[title="Table View"]').click();
		cy.contains(".paperless-list tbody tr", data.title).should("contain.text", data.category);
	});

	it("opens the matching effective revision from Desk and respects the reader's access", () => {
		const data = fixture();
		loginDeskSession("Administrator");
		visitDesk("/app/document-management-console");
		cy.get("#navbar-search").type(data.fullName);
		cy.contains(".awesomplete li", data.title).should("be.visible");
		cy.get("#navbar-search").type("{enter}");
		cy.contains(desk + " .result-section-link", data.title).closest(".result").find(".description")
			.should("be.visible").and("contain.text", data.category);
		cy.intercept("**/api/method/frappe.utils.global_search.search*").as("deskAuthorSearch");
		cy.get(desk + " .search-input").clear().type(data.author);
		cy.wait("@deskAuthorSearch");
		cy.contains(desk + " .result-section-link", data.title).click();
		cy.get(picker).should("have.value", data.effective);
		cy.location("search").should("include", "revision=" + encodeURIComponent(data.effective));

		loginDeskSession(data.reader);
		const url = "/api/method/frappe.utils.global_search.search";
		cy.request({ url, qs: { text: data.author } }).its("body.dinext_search_links").should((links) => {
			expect(links.some((row) => row.name === data.document)).to.equal(true);
		});
		cy.request({ url, qs: { text: data.alternate } }).its("body").should((body) => {
			expect((body.dinext_search_links || []).some((row) => row.name === data.document)).to.equal(false);
		});
	});
});
