import { login, selectDeskLink, visitDesk } from "../support/desk";

const fixture = Cypress.env("dmsContext");
const settings = "/app/document-management-settings/Document%20Management%20Settings";
const fieldname = "custom_dinext_link_doctypes";
const control = '[data-fieldname="' + fieldname + '"]';
const attachmentMenu = ".dms-attachment-menu";

function openSettings() {
	cy.visit(settings);
	return cy.window().its("cur_frm").should(frm => expect(frm.doctype).to.equal("Document Management Settings"));
}

function setTypes(types, viaPicker = false) {
	openSettings();
	cy.window().then(win => {
		const frm = win.cur_frm;
		win.frappe.model.clear_table(frm.doc, fieldname);
		if (!viaPicker) {
			for (const document_type of types) frm.add_child(fieldname, { document_type });
		}
		frm.refresh_field(fieldname);
		frm.dirty();
	});
	if (viaPicker) {
		for (const type of types) selectDeskLink(control, type);
	}
	cy.window().then(win => win.cur_frm.save());
	cy.window().its("cur_frm").should(frm => {
		expect(frm.is_dirty()).to.equal(false);
		expect(frm.doc[fieldname].map(row => row.document_type)).to.deep.equal(types);
	});
}

describe("DMS links without business form changes", () => {
	let originalTypes;
	afterEach(() => {
		if (!originalTypes) return;
		const types = originalTypes;
		originalTypes = undefined;
		setTypes(types);
	});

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

	it("links a Task from the DMS panel without modifying it", () => {
		let modified;
		const target = "/api/resource/Task/" + encodeURIComponent(fixture.task);
		cy.request(target).its("body.data.modified").then((value) => { modified = value; });
		visitDesk("/app/document-management-console?document=" + encodeURIComponent(fixture.document));
		cy.get(".paperless-sidebar button[data-action='reference']").click();
		selectDeskLink(".modal:visible [data-fieldname='target_doctype']", "Task");
		selectDeskLink(".modal:visible [data-fieldname='target_name']", fixture.task);
		cy.intercept("POST", "**/api/method/dinext_dms.api.link").as("reference");
		cy.contains(".modal:visible button", /^Add Reference$/).click();
		cy.wait("@reference").its("response.statusCode").should("equal", 200);
		cy.request(target).its("body.data.modified").should((value) => expect(value).to.equal(modified));
	});

	it("limits new links and restores all valid choices when the setting is cleared", () => {
		openSettings().then(frm => {
			originalTypes = frm.doc[fieldname].map(row => row.document_type);
		});
		setTypes(["Project"], true);
		cy.visit("/app/document-management-console?document=" + encodeURIComponent(fixture.document));
		cy.get(".paperless-sidebar [data-action='reference']").click();
		selectDeskLink(".modal:visible [data-fieldname='target_doctype']", "Project");
		cy.window().then(win => {
			const type = win.cur_dialog.fields_dict.target_doctype;
			return win.frappe.xcall("frappe.desk.search.search_link", {
				doctype: "DocType", txt: "Note", ...type.df.get_query(),
			});
		}).should("be.empty");
		const project = "/app/project/" + encodeURIComponent(fixture.project);
		const addDocument = attachmentMenu + ' button[aria-label="Add DMS Document"]';
		const existing = '.dms-attachment-row[data-document="' + fixture.document + '"]';
		cy.visit(project);
		cy.get(addDocument).click();
		cy.contains(attachmentMenu + " .dropdown-menu.show button", "New DMS Document").should("be.visible");
		cy.contains(attachmentMenu + " .dropdown-menu.show button", "Attach Existing Document").should("be.visible");
		cy.get(existing).should("be.visible");
		setTypes(["Task"], true);
		cy.visit(project);
		cy.get(attachmentMenu + ":visible").should("not.exist");
		cy.get(existing).should("be.visible");
		cy.get(existing).find('[aria-label="Detach DMS Document"]').click();
		cy.contains(".modal:visible button", /^Yes$/).click();
		cy.get(existing).should("not.exist");
		setTypes([]);
		cy.visit(project);
		cy.get(addDocument).click();
		cy.contains(attachmentMenu + " .dropdown-menu.show button", "Attach Existing Document").click();
		selectDeskLink('.modal:visible [data-fieldname="document"]', fixture.document);
		cy.intercept("POST", "**/api/method/dinext_dms.desk_attachments.attach").as("attach");
		cy.contains(".modal:visible button", /^Attach$/).click();
		cy.wait("@attach").its("response.statusCode").should("eq", 200);
		cy.get(existing).should("be.visible");
		cy.visit("/app/document-management-console?document=" + encodeURIComponent(fixture.document));
		cy.get(".paperless-sidebar [data-action='reference']").click();
		selectDeskLink(".modal:visible [data-fieldname='target_doctype']", "Note");
		selectDeskLink(".modal:visible [data-fieldname='target_name']", fixture.note);
		cy.intercept("POST", "**/api/method/dinext_dms.api.link").as("reference");
		cy.contains(".modal:visible button", /^Add Reference$/).click();
		cy.wait("@reference").its("response.statusCode").should("eq", 200);

		setTypes(["Project"]);
		visitDesk("/app/note/" + encodeURIComponent(fixture.note));
		const view = '.page-head:visible .inner-group-button[data-label="View"]';
		cy.get(view + " > button").should("be.visible").click({ scrollBehavior: false });
		cy.get(view + " [data-label='Documents']").should("be.visible").click({ scrollBehavior: false });
		cy.location("pathname").should("eq", "/app/document-management-console");
		cy.location("search").should((search) => {
			const params = new URLSearchParams(search);
			expect(params.get("target_doctype")).to.eq("Note");
			expect(params.get("target_name")).to.eq(fixture.note);
		});
		cy.request({
			url: "/api/method/dinext_dms.api.get_document",
			qs: { document: fixture.document },
		}).its("body.message").then(({ effective, working }) => {
			cy.contains(".doc-title", (effective || working).title).should("be.visible");
		});
	});

	it("shows the rules table in Document Management Settings", () => {
		openSettings();
		const table = "[data-fieldname='custom_dinext_link_rules']";
		cy.get(table).should("be.visible").and("contain.text", "Required Permission");
		cy.get(table).should("contain.text", "Block if Submitted");
		cy.get(table).contains("button", "Add Row").click();
		cy.get(table).find(".grid-body .grid-row .btn-open-row").last().click();
		cy.get(table).find(".grid-row-open [data-fieldname='company_field_path']").should("be.visible")
			.and("contain.text", "Company Field Path");
	});
});
