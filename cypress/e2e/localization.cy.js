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

	it("shows the configured automatic tag rule on the translated native form", () => {
		const { tag } = Cypress.env("dmsDraftTagging");
		visitRussianDesk("/app/document-tag/" + encodeURIComponent(tag));
		cy.contains(".form-layout .control-label", "Алгоритм сопоставления").should("be.visible");
		cy.window().its("cur_frm.doc.matching_algorithm").should("eq", "Exact match");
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

	it("shows category permissions in Russian on a dark mobile Desk", () => {
		const { category } = Cypress.env("dmsMetadataLayout").show;
		cy.viewport(390, 844);
		visitRussianDesk("/app/document-management-console");
		cy.get(".paperless-toolbar").should("be.visible");
		cy.document().then(doc => doc.documentElement.setAttribute("data-theme", "dark"));
		cy.window().then(win => win.frappe.set_route("Form", "Document Category", category));
		cy.window().its("cur_frm.doc.name").should("eq", category);
		cy.contains('[data-fieldname="custom_dinext_category_access"] button', "Настроить доступ к категории")
			.should("be.visible").click();
		const modal = ".modal.show:visible";
		for (const label of [
			"Роли с правом просмотра", "Подразделения с правом просмотра",
			"Роли с полным доступом", "Подразделения с полным доступом",
		]) {
			cy.contains(modal + " .control-label", label).should("be.visible");
		}
		cy.get(modal + " .modal-dialog").should($dialog => {
			const bounds = $dialog[0].getBoundingClientRect();
			expect(bounds.left).to.be.at.least(0);
			expect(bounds.right).to.be.at.most(390);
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

	function openNativeCard() {
		const { document, title } = Cypress.env("dmsProviders").native;
		visitRussianDesk("/app/document-management-console?" + new URLSearchParams({ document }));
		cy.get(".paperless-sidebar").should("contain.text", title);
	}

	it("translates file types in the existing share links list", () => {
		cy.intercept("**/api/method/document_management.frappe_document_management.utils.document_sharing.get_share_links*", {
			body: {
				message: ["Original", "Searchable PDF"].map(file_version => ({
					file_version, expires_at: "2026-12-07 12:00:00", access_count: 1, max_views: 5,
				})),
			},
		}).as("shareLinks");
		openNativeCard();
		cy.contains(".paperless-sidebar button", "Открыть внешний доступ").click();
		cy.wait("@shareLinks");
		cy.get(".modal:visible .share-link-row").should("have.length", 2)
			.and("contain.text", "Оригинал").and("contain.text", "PDF с поиском").and("contain.text", "1/5");
	});

	it("translates the default note in the native upload dialog", () => {
		cy.intercept("GET", "**/api/method/dinext_dms.console.options*").as("consoleOptions");
		openNativeCard();
		cy.wait("@consoleOptions").its("response.statusCode").should("eq", 200);
		cy.window().then(win => {
			const file = new win.File(["Synthetic version note"], "locale.txt");
			cy.stub(win.frappe.dinext_dms, "pickFiles").resolves([file]).as("versionPicker");
		});
		cy.contains(".paperless-sidebar button", /^\s*Загрузить новую версию\s*$/).click();
		cy.get("@versionPicker").should("have.been.calledOnce");
		cy.get(".modal:visible textarea[data-fieldname=change_log]").should("have.value", "Новая версия загружена");
	});

	it("translates system health index counts and endpoint names", () => {
		cy.intercept("**/api/method/document_management.frappe_document_management.doctype.document_management_settings.document_management_settings.check_system_health*", {
			body: {
				message: {
					rag_index: { valid: true, chunks: 3 },
					endpoints: { chat: { provider: "OpenAI Compatible", ok: true },
						embedding: { provider: "Local", ok: true, detail: "Local" } },
				},
			},
		}).as("systemHealth");
		visitRussianDesk("/app/document-management-settings");
		const maintenance = '.inner-group-button[data-label="' + encodeURIComponent("Обслуживание") + '"]';
		cy.get(maintenance).find("button[data-toggle=dropdown]").click();
		cy.contains(maintenance + " .dropdown-menu.show a", "Проверить состояние системы").click();
		cy.wait("@systemHealth");
		cy.get(".modal:visible .msgprint").should("contain.text", "Фрагменты (3)")
			.and("contain.text", "Чат (").and("contain.text", "Эмбеддинги (").and("contain.text", "Локально");
	});
});
