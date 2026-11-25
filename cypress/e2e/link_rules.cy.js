import { login, selectDeskLink, visitDesk } from "../support/desk";

const fixture = Cypress.env("dmsContext");

describe("DMS links without business form changes", () => {
	beforeEach(() => {
		expect(fixture, "synthetic context fixture").to.be.an("object");
		login("Administrator");
	});

	it("puts Task fields in Details and saves the task", () => {
		visitDesk("/app/task/" + encodeURIComponent(fixture.task));
		cy.contains(".form-tabs-list .nav-link", /^Details$/).should("have.class", "active");
		cy.get(".form-tabs-list").should("not.contain.text", "Documents");
		for (const field of ["subject", "project", "status", "description"]) {
			cy.get(".form-layout .tab-pane.active [data-fieldname='" + field + "']").should("exist");
		}
		const changed = "Synthetic task saved after DMS cleanup " + Date.now();
		cy.window().then((win) => win.cur_frm.set_value("description", "<p>" + changed + "</p>")
			.then(() => win.cur_frm.save()));
		cy.reload();
		cy.window().its("cur_frm.doc.description").should("include", changed);
	});

	it("links a Note from the DMS panel without modifying it", () => {
		let modified;
		const note = "/api/resource/Note/" + encodeURIComponent(fixture.note);
		cy.request(note).its("body.data.modified").then((value) => { modified = value; });
		visitDesk("/app/document-management-console?document=" + encodeURIComponent(fixture.document));
		cy.get(".paperless-sidebar button[data-action='reference']").click();
		selectDeskLink(".modal:visible [data-fieldname='target_doctype']", "Note");
		selectDeskLink(".modal:visible [data-fieldname='target_name']", fixture.note);
		cy.intercept("POST", "**/api/method/dinext_dms.api.link").as("reference");
		cy.contains(".modal:visible button", /^Add Reference$/).click();
		cy.wait("@reference").its("response.statusCode").should("equal", 200);
		cy.request(note).its("body.data.modified").should((value) => expect(value).to.equal(modified));
	});

	it("shows the rules table in Document Management Settings", () => {
		visitDesk("/app/document-management-settings");
		const table = "[data-fieldname='custom_dinext_link_rules']";
		cy.get(table).should("be.visible").and("contain.text", "Required Permission");
		cy.get(table).should("contain.text", "Block if Submitted");
		cy.get(table).contains("button", "Add Row").should("be.visible");
	});
});
