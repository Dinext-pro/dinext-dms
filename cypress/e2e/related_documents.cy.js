import { expandDesktopSearch, loginDeskSession, selectDeskLink, visitDesk } from "../support/desk";

const fixture = Cypress.env("dmsRelatedDocuments");
const base = "/app/document-management-console";
const filter = "button[data-dms-related-filter]";
const card = ".managed-sidebar";
const row = card + " .dms-related-row";
const viewMenu = '.page-head:visible .inner-group-button[data-label="View"]';
const statusMethod = "**/api/method/dinext_dms.console.has_related_documents*";

function form(doctype, name) {
	return "/app/" + doctype.toLowerCase().replaceAll(" ", "-") + "/" + encodeURIComponent(name);
}

function selectProject(name) {
	const modal = ".modal.show";
	selectDeskLink(modal + " [data-fieldname='target_doctype']", "Project");
	selectDeskLink(modal + " [data-fieldname='target_name']", name);
}

function checkContext(doctype, name) {
	cy.location("pathname").should("eq", base);
	cy.location("search").should((query) => {
		const params = new URLSearchParams(query);
		expect(params.get("target_doctype")).to.eq(doctype);
		expect(params.get("target_name")).to.eq(name);
	});
	cy.get(filter).should("have.attr", "aria-pressed", "true").and("contain.text", name);
	cy.get(".paperless-toolbar select[data-fieldname='scope']").should("have.value", "related");
}

describe("Related records in the DMS console", () => {
	it("links a project, filters by it, reloads, and unlinks it from the sidebar", () => {
		const project = fixture.linkTarget;
		loginDeskSession("Administrator");
		visitDesk(base + "?" + new URLSearchParams({ document: fixture.document }));
		cy.get("#dms-console-revision").should("have.value", fixture.revision);
		cy.get(card + " [data-action='reference']").click();
		selectProject(project);
		cy.intercept("POST", "**/api/method/dinext_dms.api.link").as("link");
		cy.contains(".modal.show button.btn-primary", "Add Reference").click();
		cy.wait("@link").its("response.statusCode").should("eq", 200);
		cy.contains(row, project).should("exist");
		cy.get("#dms-console-revision").should("have.value", fixture.revision);

		expandDesktopSearch();
		cy.get(filter).click();
		selectProject(project);
		cy.contains(".modal.show button.btn-primary", "Apply Filters").click();
		checkContext("Project", project);
		cy.get(".doc-title").should("have.length", 1).and("contain.text", fixture.title);
		cy.reload();
		checkContext("Project", project);
		cy.contains(".doc-title", fixture.title).click();
		cy.contains(row, project).find("[data-action='unlink-reference']").scrollIntoView().click();
		cy.intercept("POST", "**/api/method/dinext_dms.api.unlink").as("unlink");
		cy.contains(".modal.show button", "Yes").click();
		cy.wait("@unlink").its("response.statusCode").should("eq", 200);
		cy.contains(row, project).should("not.exist");
		cy.get(".doc-title").should("not.exist");

		cy.intercept("GET", statusMethod).as("relatedStatus");
		visitDesk(form("Project", project));
		cy.wait("@relatedStatus").its("response.body.message").should("eq", false);
		cy.get(viewMenu + " [data-label='Documents']").should("not.exist");
	});

	for (const doctype of ["Project", "Project Portfolio", "Task", "Issue"]) {
		it(`opens matching documents from View → Documents on ${doctype}`, () => {
			const name = fixture.targets[doctype];
			loginDeskSession("Administrator");
			cy.viewport(1440, 900);
			cy.intercept("GET", statusMethod).as("relatedStatus");
			visitDesk(form(doctype, name));
			cy.wait("@relatedStatus").its("response.body.message").should("eq", true);
			cy.window().then((win) => new Cypress.Promise((resolve) => win.frappe.after_ajax(resolve)));
			cy.get(viewMenu + " [data-label='Documents']").should("exist");
			cy.get(viewMenu + " > button").should("be.visible").click({ scrollBehavior: false });
			cy.get(viewMenu + " [data-label='Documents']").should("be.visible").click({ scrollBehavior: false });
			checkContext(doctype, name);
			cy.get(".doc-title").should("have.length", 1).and("contain.text", fixture.title);
			cy.go("back");
			cy.window().its("cur_frm.docname").should("eq", name);
		});
	}
});
