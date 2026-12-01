import { login, selectDeskLink, visitDesk } from "../support/desk";

const api = "/api/method/dinext_dms.attachments.";
const sourceType = "Project";
const company = Cypress.env("attachmentCompany") || "DMS Acceptance Company";
const category = Cypress.env("attachmentCategory") || "DMS Acceptance Archive";
const sourceField = '.dinext-attachments [data-fieldname="source_doctype"]';
const fileRow = ".dinext-attachments-list tbody tr";
const confirm = ".modal:visible .dinext-attachments-confirm";
const results = ".dinext-attachments-results";

function upload(filename, content, sourceRecord) {
	return cy.window().then(async (win) => {
		const data = new win.FormData();
		data.set("doctype", sourceType);
		data.set("docname", sourceRecord);
		data.set("is_private", "1");
		data.set("file", new win.File([content], filename));
		const response = await win.fetch("/api/method/upload_file", {
			method: "POST",
			headers: { "X-Frappe-CSRF-Token": win.frappe.csrf_token },
			body: data,
		});
		const result = await response.json();
		expect(response.status, `upload ${filename} (${result.exc_type || "File"})`).to.eq(200);
		return result.message;
	});
}

function list(prefix) {
	cy.intercept({ method: "GET", pathname: api + "options", query: { source_doctype: sourceType } }).as("projectOptions");
	cy.intercept({ method: "GET", pathname: api + "candidates" }, (request) => {
		if (String(request.query.filters || "").includes(prefix)) request.alias = "attachmentSearch";
	});
	selectDeskLink(sourceField, sourceType);
	cy.get('.dinext-attachments [data-fieldname="project"]').should("be.visible");
	cy.get('.dinext-attachments [data-fieldname="search"] input').clear().type(prefix).should("have.value", prefix);
	cy.get(".dinext-attachments-filter-form").submit();
	cy.wait("@attachmentSearch").its("response.statusCode").should("eq", 200);
	cy.get("@projectOptions.all").should("have.length", 1);
}

function candidates(prefix, sourceRecord) {
	return cy.request({
		url: api + "candidates",
		qs: { source_doctype: sourceType, filters: JSON.stringify({ search: prefix, record: sourceRecord }) },
	}).its("body.message.items");
}

function screenshot(name) {
	if (Cypress.env("captureAttachmentEvidence")) {
		cy.screenshot(name, { capture: "viewport", overwrite: true });
	}
}

describe("Dinext attachment registration", () => {
	beforeEach(() => {
		login("Administrator");
		visitDesk("/app/document-management");
		cy.contains(".shortcut-widget-box", "Add from Dinext Attachments").should("be.visible");
	});

	it("filters and previews attached files without registering them on cancel", () => {
		const sourceRecord = Cypress.env("attachmentBrowseSource");
		expect(sourceRecord, "synthetic browsing Project").to.be.a("string").and.not.be.empty;
		const prefix = `D42-${Date.now().toString(36)}`;
		const filename = `План опрессовки линии D-42 ${prefix}.txt`;
		const unsupported = `Показания манометра линии D-42 ${prefix}.csv`;
		const content = `Поднять давление в линии D-42 до 5 бар и записать показания через 15 минут. Партия ${prefix}.`;
		upload(filename, content, sourceRecord);
		upload(unsupported, "plan,synthetic", sourceRecord);
		login();
		visitDesk("/app/document-management");
		cy.intercept("POST", api + "register_selected").as("register");
		cy.contains(".shortcut-widget-box", "Add from Dinext Attachments").click();
		cy.location("pathname").should("eq", "/app/dinext-attachments");
		cy.get(sourceField).find("input").should("have.value", "");
		cy.get('.dinext-attachments [data-fieldname="search"]').should("not.exist");
		selectDeskLink(sourceField, "Customer");
		cy.get('.dinext-attachments [data-fieldname="record"]').should("be.visible");
		cy.get('.dinext-attachments [data-fieldname="project"]').should("not.exist");

		list(prefix);
		const format = '.dinext-attachments [data-fieldname="format"] select';
		cy.get(format).select("txt");
		cy.contains(".dinext-attachments button", "Apply Filters").click();
		cy.contains(fileRow, filename).should("be.visible");
		cy.contains(fileRow, unsupported).should("not.exist");
		cy.get(format).select("");
		cy.contains(".dinext-attachments button", "Apply Filters").click();
		cy.contains(fileRow, unsupported).within(() => {
			cy.contains("Unsupported Format").should("be.visible");
			cy.get('input[type="checkbox"]').should("be.disabled");
		});
		cy.contains(fileRow, filename).within(() => {
			cy.contains(sourceRecord).should("be.visible");
			cy.contains("a", "Preview Attachment").should("have.attr", "target", "_blank")
				.invoke("attr", "href").then((url) => {
					cy.request(url).then(({ body, headers }) => {
						expect(body).to.eq(content);
						expect(headers["content-disposition"]).to.match(/^inline(?:;|$)/i);
					});
				});
			cy.get('input[type="checkbox"]').check();
		});
		cy.window().then((win) => win.frappe.ui.set_theme("dark"));
		cy.get("html").should("have.attr", "data-theme", "dark");
		cy.contains(fileRow, filename).should("be.visible");
		cy.window().then((win) => win.frappe.ui.set_theme("light"));
		cy.get("html").should("have.attr", "data-theme", "light");
		screenshot("01-attachment-filters-and-list");
		cy.contains(".dinext-attachments button", "Review Selection").click();
		cy.get(confirm).within(() => {
			cy.contains(filename).should("be.visible");
			cy.contains(sourceRecord).should("be.visible");
			cy.contains(unsupported).should("not.exist");
		});
		cy.contains(".modal:visible button", "Cancel").click();
		cy.get(confirm).should("not.exist");
		cy.get("@register.all").should("have.length", 0);
		candidates(prefix, sourceRecord).then((items) => {
			expect(items.find((item) => item.filename === filename).state).to.eq("available");
		});
	});

	it("shows per-file registration results and preserves the source attachment", () => {
		const sourceRecord = Cypress.env("attachmentSource");
		expect(sourceRecord, "synthetic registration Project").to.be.a("string").and.not.be.empty;
		const prefix = `D42-${Date.now().toString(36)}`;
		const title = `Акт обследования насосной линии D-42 ${prefix}`;
		const filename = `${title}.txt`;
		const addendum = `Дополнение к акту D-42 ${prefix}.txt`;
		const invalid = `Лист замеров линии D-42 ${prefix}.txt`;
		const unselected = `Журнал обслуживания линии D-42 ${prefix}.txt`;
		const content = [
			"Акт обследования насосной линии D-42",
			"Осмотр провели 18.11.2026 на насосной станции.",
			"Давление составило 4,8 бар, температура корпуса достигла 43 °C.",
			"На плановом обслуживании нужно заменить уплотнение насоса.",
			`Номер тестовой партии ${prefix}.`,
		].join("\n");
		upload(filename, content, sourceRecord).as("sourceFile", { type: "static" });
		upload(addendum, `Supplementary inspection readings ${prefix}`, sourceRecord);
		upload(invalid, Uint8Array.of(0xff, 0xfe, 0xff), sourceRecord);
		upload(unselected, `Supplement for ${prefix}`, sourceRecord);
		login();
		visitDesk("/app/document-management");

		cy.contains(".shortcut-widget-box", "Add from Dinext Attachments").click();
		list(prefix);
		cy.contains(fileRow, filename).find('input[type="checkbox"]').check();
		cy.contains(fileRow, addendum).find('input[type="checkbox"]').check();
		cy.contains(fileRow, invalid).find('input[type="checkbox"]').check();
		cy.contains(fileRow, unselected).find('input[type="checkbox"]').should("not.be.checked");
		cy.contains(".dinext-attachments button", "Review Selection").click();
		cy.get(confirm).within(() => {
			cy.contains(filename).should("be.visible");
			cy.contains(invalid).should("be.visible");
			cy.contains(unselected).should("not.exist");
		});
		cy.contains(".modal:visible button", "Register Selected Attachments").should("be.disabled");
		cy.get('.modal:visible [data-fieldname="company"] select').select(company);
		cy.get('.modal:visible [data-fieldname="category"] select').select(category);
		cy.intercept("POST", api + "register_selected").as("registerBatch");
		cy.contains(".modal:visible button", "Register Selected Attachments").click();
		cy.wait("@registerBatch").then(({ request, response }) => {
			expect(response.statusCode).to.equal(200);
			const added = response.body.message.items.filter((item) => item.status === "added");
			expect(new Set(added.map((item) => item.document)).size).to.equal(2);
			const identities = (items) => items.map(({ file, document, revision }) => ({ file, document, revision }));
			cy.window().then((win) => cy.request({
				method: "POST", url: api + "register_selected", body: request.body, log: false,
				headers: { "Content-Type": "application/json", "X-Frappe-CSRF-Token": win.frappe.csrf_token },
			})).its("body.message.items").then((items) => {
				expect(identities(items.filter((item) => item.status === "skipped"))).to.have.deep.members(identities(added));
				expect(items.filter((item) => item.status === "error")).to.have.length(1);
			});
		});
		cy.contains(`${results} tbody tr`, invalid).within(() => {
			cy.contains("Registration Failed").should("be.visible");
			cy.contains("Use UTF-8 for plain text documents.").should("be.visible");
			cy.get("a").should("not.exist");
		});
		cy.contains(`${results} tbody tr`, filename).within(() => {
			cy.contains("Added").should("be.visible");
			cy.contains("a", "Open Document").should("be.visible");
		});
		cy.get(results).should("not.contain", unselected);
		cy.get(".modal-backdrop").should("not.exist");
		screenshot("02-attachment-registration-result");

		candidates(prefix, sourceRecord).then((items) => {
			expect(items.find((item) => item.filename === unselected).state).to.eq("available");
			expect(items.find((item) => item.filename === filename).state).to.eq("registered");
		});
		cy.get("@sourceFile").then((original) => {
			cy.request("/api/resource/File/" + encodeURIComponent(original.name))
				.its("body.data").should("include", {
					attached_to_doctype: sourceType,
					attached_to_name: sourceRecord,
					file_url: original.file_url,
					is_private: 1,
				});
			cy.request(original.file_url).its("body").should("eq", content);
		});
		cy.contains(`${results} tbody tr`, filename).contains("a", "Open Document").click();
		cy.location("pathname").should("eq", "/app/document-management-console");
		cy.get(".paperless-sidebar .sidebar-header").contains(title).should("be.visible");
		cy.get("#dms-console-revision option:checked")
			.should("contain", "Revision 1 · Submitted").and("contain", "Effective Revision");
		cy.get('.paperless-sidebar [role="tab"][data-fieldname="tab_details"]').click();
		const relation = ".paperless-sidebar .dms-sidebar-relations a";
		cy.contains(relation, `Project: ${sourceRecord}`).should("be.visible");
		cy.get('.paperless-sidebar a[aria-label="Download Original File"]').invoke("attr", "href").then((url) => {
			cy.request(url).its("body").should("eq", content);
		});
		screenshot("03-registered-attachment-document");
		cy.contains(relation, `Project: ${sourceRecord}`).click();
		cy.location("pathname").should("eq", "/app/project/" + encodeURIComponent(sourceRecord));
	});

});
