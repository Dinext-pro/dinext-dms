import { expandDesktopSearch, loginDeskSession, selectRelatedFilterRecord, visitDesk } from "../support/desk";

const fixture = Cypress.env("dmsRelatedDocuments");
const base = "/app/document-management-console";
const filter = "button[data-dms-related-filter]";
const card = ".managed-sidebar";
const row = card + " .dms-related-row";
const detailsTab = card + ' [role="tab"][data-fieldname="tab_details"]';
const referenceButton = card + ' .sidebar-footer [data-action="reference"]';
const viewMenu = '.page-head:visible .inner-group-button[data-label="View"]';
const formMethod = "**/api/method/frappe.desk.form.load.getdoc*";

function form(doctype, name) {
	return "/app/" + doctype.toLowerCase().replaceAll(" ", "-") + "/" + encodeURIComponent(name);
}

function checkContext(doctype, name) {
	cy.location("pathname").should("eq", base);
	cy.location("search").should((query) => {
		const params = new URLSearchParams(query);
		expect(params.get("target_doctype")).to.eq(doctype);
		expect(params.get("target_name")).to.eq(name);
	});
	cy.get(filter).should("have.attr", "aria-pressed", "true").and("contain.text", name);
	cy.get('[data-dms-revision-filter="working"]').should("have.attr", "aria-pressed", "false");
}

describe("Related records in the DMS console", () => {
	it("links a project, filters by it, and removes the link from the footer editor", () => {
		const project = fixture.linkTarget;
		loginDeskSession("Administrator");
		visitDesk(base + "?" + new URLSearchParams({ document: fixture.document }));
		cy.get("#dms-console-revision").should("have.value", fixture.revision);
		cy.get(referenceButton).click();
		selectRelatedFilterRecord("Project", project);
		cy.intercept("POST", "**/api/method/dinext_dms.api.link").as("link");
		cy.contains(".modal.show button.btn-primary", "Add Reference").click();
		cy.wait("@link").its("response.statusCode").should("eq", 200);
		cy.get(detailsTab).click();
		cy.contains(row, project).should("be.visible");
		cy.get("#dms-console-revision").should("have.value", fixture.revision);

		expandDesktopSearch();
		cy.get(filter).click();
		selectRelatedFilterRecord("Project", project);
		cy.contains(".modal.show button.btn-primary", "Apply Filters").click();
		checkContext("Project", project);
		cy.get(".doc-title").should("have.length", 1).and("contain.text", fixture.title);
		cy.reload();
		checkContext("Project", project);
		cy.contains(".doc-title", fixture.title).click();
		cy.get(detailsTab).click();
		cy.get(referenceButton).click();
		cy.contains(".modal.show .dms-reference-entry", project).find("[data-action='unlink-reference']").click();
		cy.intercept("POST", "**/api/method/dinext_dms.api.unlink").as("unlink");
		cy.contains(".modal.show button", "Yes").click();
		cy.wait("@unlink").its("response.statusCode").should("eq", 200);
		cy.contains(row, project).should("not.exist");
		cy.get(".doc-title").should("not.exist");

		cy.intercept(formMethod).as("relatedForm");
		visitDesk(form("Project", project));
		cy.wait("@relatedForm").its("response.body.docinfo").should((info) => {
			expect(info.dms_attachments?.has_related_documents).not.to.eq(true);
		});
		cy.get(viewMenu + " [data-label='Documents']").should("not.exist");
	});

	it("combines a project, task and company and restores them from a named view", () => {
		const company = Cypress.env("documentConsole").company;
		const records = [
			{ doctype: "Project", name: fixture.targets.Project },
			{ doctype: "Task", name: fixture.targets.Task },
			{ doctype: "Company", name: company },
		];
		const working = '[data-dms-revision-filter="working"]';
		const errors = '[data-dms-revision-filter="errors"]';
		const views = ".saved-view-box select";
		const viewName = "DMS-LOCAL-DEMO Filters " + Date.now();

		loginDeskSession("Administrator");
		cy.viewport(1440, 900);
		visitDesk(base);
		cy.get(filter).click();
		cy.window().its("cur_dialog.display").should("eq", true);
		cy.intercept("POST", "**/api/method/frappe.desk.search.search_link", (request) => {
			const args = typeof request.body === "string"
				? Object.fromEntries(new URLSearchParams(request.body)) : request.body;
			if (args.query === "dinext_dms.target_picker.search_types" && args.txt === "Integration Request") {
				request.alias = "unlinkedType";
			}
		});
		cy.get('.modal.show input[data-fieldname="target_doctype"]').type("Integration Request");
		cy.wait("@unlinkedType").its("response.body.message").should("deep.eq", []);
		for (const { doctype, name } of records) {
			selectRelatedFilterRecord(doctype, name);
			cy.contains(".modal.show button", "Add to filter").click();
		}
		cy.get(".dms-selected-related-records li").should("have.length", records.length);
		cy.contains(".modal.show button.btn-primary", "Apply Filters").click();
		cy.location("search").should((query) => {
			expect(JSON.parse(new URLSearchParams(query).get("related_records"))).to.deep.equal(records);
		});
		cy.get(".doc-title").should("have.length", 1).and("contain.text", fixture.title);

		cy.reload();
		cy.get(filter).should("have.attr", "aria-pressed", "true").click();
		cy.get(".dms-selected-related-records li").should("have.length", records.length);
		cy.get(".dms-selected-related-records button").eq(1).click();
		cy.get(".dms-selected-related-records li").should("have.length", 2);
		cy.contains(".modal.show button.btn-primary", "Apply Filters").click();

		cy.get(working).click().should("have.attr", "aria-pressed", "true");
		cy.get(errors).click().should("have.attr", "aria-pressed", "true");
		cy.get('.saved-view-box button[title="Save current view"]').click();
		cy.get('.modal:visible [data-fieldname="view_name"] input').type(viewName);
		cy.contains(".modal:visible button", /^Submit$/).click();
		cy.get(views + " option:selected").should("have.text", viewName);

		cy.reload();
		cy.get(views + " option:selected").should("have.text", viewName);
		cy.viewport(1024, 900);
		cy.get('.paperless-toolbar select[aria-label="Sort"]').should(($sort) => {
			const bar = $sort[0].closest(".paperless-toolbar");
			const input = bar.querySelector(".search-box").getBoundingClientRect();
			const saved = bar.querySelector(".saved-view-box select").getBoundingClientRect();
			expect(saved.top).to.be.at.least(input.bottom);
			expect($sort[0].getBoundingClientRect().bottom).to.be.closeTo(saved.bottom, 1);
			expect(bar.querySelector(".tags-dropdown-btn").getBoundingClientRect().bottom).to.be.closeTo(input.bottom, 1);
		});
		cy.get(working).should("have.attr", "aria-pressed", "true");
		cy.get(errors).should("have.attr", "aria-pressed", "true");
		cy.get(filter).click();
		cy.get(".dms-selected-related-records li").should("have.length", 2).and("contain.text", company);
		cy.contains(".modal.show button.btn-primary", "Apply Filters").click();
		cy.get('.saved-view-box button[title="Delete saved view"]').click();
		cy.contains(".modal:visible button", "Yes").click();
		cy.get(views).should("not.contain.text", viewName);
	});

	for (const doctype of ["Project", "Project Portfolio", "Task", "Issue"]) {
		it(`opens matching documents from View → Documents on ${doctype}`, () => {
			const name = fixture.targets[doctype];
			loginDeskSession("Administrator");
			cy.viewport(1440, 900);
			cy.intercept(formMethod).as("relatedForm");
			visitDesk(form(doctype, name));
			cy.wait("@relatedForm").its("response.body.docinfo.dms_attachments.has_related_documents").should("eq", true);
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
