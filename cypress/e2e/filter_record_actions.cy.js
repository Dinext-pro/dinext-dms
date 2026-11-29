import { login, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const filters = [
	{
		kind: "category", doctype: "Document Category", field: "category_name", title: "New Category",
		button: ".categories-dropdown-btn", list: ".categories-dropdown-list", editField: "only_me", editValue: 1,
		width: 1440,
	},
	{
		kind: "tag", doctype: "Document Tag", field: "tag_name", title: "New Tag",
		button: ".tags-dropdown-btn", list: ".tags-dropdown-list", editField: "is_active", editValue: 0,
		width: 390,
	},
];

function filterRow(list, name) {
	return cy.contains(list + " label", name).closest(".filter-option-row");
}

function returnToConsole() {
	cy.window().then((win) => win.frappe.set_route("document-management-console"));
	cy.location("pathname").should("eq", consolePath);
}

function checkForm(config, name) {
	cy.location("pathname").should("match", new RegExp("/app/document-" + config.kind + "/"));
	cy.window().should((win) => {
		const form = win.cur_frm;
		expect(form?.doctype).to.eq(config.doctype);
		if (name) expect(form.docname).to.eq(name);
		else expect(form.is_new()).to.be.ok;
	});
	const field = name ? config.editField : config.field;
	cy.get(`[data-fieldname="${field}"] input`).filter(":visible").should("be.visible");
}

describe("Manage categories and tags from document filters", () => {
	for (const config of filters) {
		it(`creates and edits a ${config.kind} in its standard form and refreshes the filter`, () => {
			const name = "DMS-LOCAL-DEMO Filter " + config.kind + " " + Date.now();
			cy.viewport(config.width, 900);
			login("Administrator");
			visitDesk(consolePath);
			cy.get(config.button).click();
			cy.get(config.list).children().last().should("have.attr", "data-dms-filter-create", config.kind)
				.and("contain.text", config.title).click();
			checkForm(config);
			cy.get(`[data-fieldname="${config.field}"] input`).filter(":visible").type(name).blur();
			cy.window().its("cur_frm.doc." + config.field).should("eq", name);
			cy.window().then(async (win) => {
				const form = win.cur_frm;
				if (config.kind === "category") await form.set_value("custom_dinext_mode", "Archive");
				await form.save();
			});
			checkForm(config, name);

			returnToConsole();
			cy.get(config.button).click();
			filterRow(config.list, name).find("input[type=checkbox]").should("not.be.checked");
			filterRow(config.list, name).find("[data-dms-filter-edit]").scrollIntoView()
				.should("have.attr", "aria-label", "Edit " + name).click();
			checkForm(config, name);
			cy.window().then(async (win) => {
				const form = win.cur_frm;
				await form.set_value(config.editField, config.editValue);
				await form.save();
				const updated = await win.frappe.db.get_value(config.doctype, name, config.editField);
				expect(updated.message[config.editField]).to.eq(config.editValue);
			});

			returnToConsole();
			cy.get(config.button).click();
			filterRow(config.list, name).find("input[type=checkbox]").should("not.be.checked").check();
			filterRow(config.list, name).find("input[type=checkbox]").should("be.checked").uncheck();
			cy.window().then((win) => win.frappe.call("frappe.client.delete", { doctype: config.doctype, name }));
		});
	}

	it("keeps native filter rows usable when no adapter is loaded", () => {
		const fixture = Cypress.env("dmsSearchToolbar");
		login("Administrator");
		cy.intercept("**/api/method/frappe.desk.desk_page.getpage*", (request) => {
			request.continue((response) => {
				const page = response.body?.docs?.find((doc) => doc.name === "document-management-console");
				if (page?.script) page.script += "\nfrappe.document_management.console_adapter = undefined;\n";
			});
		});
		visitDesk(consolePath);
		cy.get(".paperless-app").should("not.have.attr", "data-dms-search-layout");
		for (const [config, name] of [[filters[0], fixture.category], [filters[1], fixture.tag]]) {
			cy.get(config.button).click();
			cy.contains(config.list + " label", name).find("input[type=checkbox]").check().should("be.checked");
			cy.get(config.list).find("[data-dms-filter-edit], [data-dms-filter-create]").should("not.exist");
			cy.get(config.button).click();
		}
	});

	it("keeps the category and tag checkbox filters available to a reader", () => {
		const fixture = Cypress.env("dmsSearchToolbar");
		login("dms-reader@example.test");
		visitDesk(consolePath);
		for (const [config, name] of [[filters[0], fixture.category], [filters[1], fixture.tag]]) {
			cy.get(config.button).click();
			cy.contains(config.list + " label", name).find("input[type=checkbox]").should("not.be.checked");
			cy.get(config.list).find("[data-dms-filter-edit], [data-dms-filter-create]").should("not.exist");
			cy.get(config.button).click();
		}
	});
});
