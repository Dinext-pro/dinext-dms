import { loginDeskSession, visitDesk } from "../support/desk";

function visitRussianDesk(path) {
	visitDesk(path);
	cy.window().its("frappe.boot.lang").should("eq", "ru");
}

describe("DMS Russian localization", () => {
	beforeEach(() => loginDeskSession(Cypress.env("dmsLocalizationUser")));

	it("translates document fields and tabs in the console", () => {
		const { document, revision, category: title } = Cypress.env("dmsMetadataLayout").show;
		const params = new URLSearchParams({ document, revision });
		visitRussianDesk("/app/document-management-console?" + params);
		cy.get(".paperless-sidebar").should("contain.text", title);
		cy.contains(".dms-card-layout [role=tab]", "Распознавание текста").click();
		cy.contains(".dms-card-layout", "Распознанный текст").should("be.visible");
	});

	it("translates the installed management settings form", () => {
		visitRussianDesk("/app/document-management-settings");
		cy.window().its("cur_frm.doctype").should("eq", "Document Management Settings");
		cy.contains(".page-head", "Настройки управления документами").should("be.visible");
		cy.contains(".form-layout .control-label", "Версионирование полей").should("exist");
		cy.contains(".form-layout", "Активные провайдеры ИИ").should("exist");
	});

	it("uses translated field choices without changing the stored fieldname", () => {
		const { category } = Cypress.env("dmsMetadataLayout").show;
		const rules = "custom_dinext_field_rules";
		const grid = '[data-fieldname="' + rules + '"]';
		const field = grid + ' select[data-fieldname="fieldname"]:visible';

		visitRussianDesk("/app/document-category/" + encodeURIComponent(category));
		cy.window().should(win => {
			const options = win.cur_frm?.fields_dict[rules]?.grid.docfields.find(df => df.fieldname === "fieldname").options;
			expect(options).to.deep.include({ value: "description", label: "Описание" });
		});
		cy.get(grid + " .grid-add-row").filter(":visible").click();
		cy.get(grid + " .grid-body .grid-row").last().find(".btn-open-row").click();
		cy.get(field).select("Описание").should("have.value", "description");
		cy.window().should(win => {
			expect(win.cur_frm.doc[rules].at(-1).fieldname).to.eq("description");
		});
	});

	it("uses the action translation and returns Russian validation errors", () => {
		const { document } = Cypress.env("dmsProviders").managed;
		visitRussianDesk("/app/document-management-console");
		cy.window().should(win => expect(win.__("Open", null, "DMS action")).to.eq("Открыть"));
		cy.request({
			url: "/api/method/dinext_dms.console.get_revision_fields",
			qs: { document },
			failOnStatusCode: false,
			log: false,
		}).then(({ status, body }) => {
			expect(status).to.be.within(400, 499);
			const messages = JSON.parse(body._server_messages).map(message => JSON.parse(message).message);
			expect(messages).to.include("Выберите редакцию.");
		});
	});
});
