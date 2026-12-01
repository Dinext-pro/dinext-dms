import { confirmUpload, login, selectDeskLink, selectUploadFiles, uploadModal, visitDesk } from "../support/desk";

const api = "/api/method/dinext_dms.api.";
const consolePath = "/app/document-management-console";
const sidebar = ".paperless-sidebar";
const revision = "#dms-console-revision option:checked";
const fixture = Cypress.env("documentConsole") || {};
const company = fixture.company || "DMS Acceptance Company";
const archive = fixture.archive || "DMS Acceptance Archive";
const controlled = fixture.controlled || "DMS Acceptance Controlled";

function newDraft(title, category, project) {
	cy.intercept("POST", api + "ingest").as("saveDraft");
	visitDesk(consolePath);
	cy.contains(".paperless-toolbar button", "New Document").click();
	cy.get(".modal:visible").within(() => {
		cy.get('[data-fieldname="document_number"]').should("not.exist");
		cy.get('[data-fieldname="title"] input').type(title);
		cy.get('[data-fieldname="category"] select').select(category);
		cy.get('[data-fieldname="company"] select').select(company);
		if (project) {
			selectDeskLink('[data-fieldname="primary_doctype"]', "Project");
			selectDeskLink('[data-fieldname="primary_name"]', project);
			cy.window().should((win) => {
				expect(win.cur_dialog.get_value("primary_name")).to.equal(project);
			});
		}
		cy.contains('[data-fieldname="choose_original"] button', /^Upload$/).click();
	});
	selectUploadFiles({
		contents: Cypress.Buffer.from("Synthetic console document " + title),
		fileName: "acceptance.txt",
		mimeType: "text/plain",
	}, { dragDrop: true });
	cy.contains(".modal:visible button", /^Save Draft$/).click();
	cy.wait("@saveDraft").then(({ response }) => {
		expect(response.statusCode).to.eq(200);
		const { document, document_number: number } = response.body.message;
		expect(number).to.be.a("string").and.to.eq(document);
	});
	cy.get(revision).should("contain", "Working Revision");
}

describe("Dinext document actions in the native console", () => {
	beforeEach(() => login());

	it("clears the chosen record when switching to another installed DocType", () => {
		expect(fixture.project, "synthetic context record").to.be.a("string").and.not.be.empty;
		visitDesk(consolePath);
		cy.contains(".paperless-toolbar button", "New Document").click();
		cy.get(".modal:visible").within(() => {
			const type = '[data-fieldname="primary_doctype"]';
			const record = '[data-fieldname="primary_name"]';
			selectDeskLink(type, "Project");
			selectDeskLink(record, fixture.project);
			selectDeskLink(type, "Note");
			cy.get(record).find("input").should("be.visible").and("have.value", "");
			cy.window().should((win) => {
				expect(win.cur_dialog.get_value("primary_doctype")).to.eq("Note");
			});
		});
	});

	it("loads the Dinext provider through the native Desk page", () => {
		cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*").as("dinextList");
		cy.intercept("**/api/method/**document_management_console.get_documents*").as("standaloneList");
		visitDesk(consolePath);
		cy.wait("@dinextList").its("response.statusCode").should("eq", 200);

		cy.get('.paperless-toolbar [data-dms-revision-filter="working"]').should("be.visible");
		cy.get('.paperless-toolbar [data-dms-revision-filter="errors"]').should("be.visible");
		const queueLabel = Cypress.env("dmsPersonalQueueLabel") || "My Tasks";
		cy.get('.paperless-toolbar button[aria-label="' + queueLabel + '"]').should("be.visible");
		cy.get(".statuses-dropdown-btn").should("not.exist");
		cy.get(".paperless-toolbar .btn-upload").should("contain", "New Document");
		cy.get("@standaloneList.all").should("have.length", 0);
	});

	it("keeps an unavailable saved view blocked when refreshing the console", () => {
		cy.intercept("GET", "**/api/method/dinext_dms.console.list_saved_views*", {
			message: [{ name: "unavailable", view_name: "Unavailable view", filters: null }],
		});
		visitDesk(consolePath);
		cy.get(".saved-view-box select").select("Unavailable view");
		cy.contains("One or more saved filters are unavailable.").should("be.visible");

		cy.get(".paperless-toolbar > .btn-refresh").filter(":has(.fa-refresh)").click();
		cy.contains("One or more saved filters are unavailable.").should("be.visible");
		cy.contains("button", "Reset Filters").click();
		cy.contains("One or more saved filters are unavailable.").should("not.exist");
	});

	it("submits a document directly and finds it from the console", () => {
		const title = "Archive console " + Date.now();
		newDraft(title, archive, fixture.project);
		cy.get(sidebar).find('button[data-action="submit"]').click();
		cy.get(revision).should("contain", "Effective Revision").and("contain", "Revision 1 · Submitted");
		cy.get(sidebar).find('a[aria-label="Download Original File"]').invoke("attr", "href").then((url) => {
			cy.request(url).its("body").should("eq", "Synthetic console document " + title);
		});
		cy.get(sidebar + " .btn-close-sidebar").click();
		cy.get(".paperless-toolbar .search-box input").type(title);
		cy.get(".paperless-card .doc-title").contains(title).should("be.visible");
		cy.get("@saveDraft").its("response.body.message.document").then((id) => {
			cy.contains(".paperless-card .doc-title", title).should("contain.text", id)
				.closest(".paperless-card").find(".doc-meta").should("not.exist");
			const query = id.toLowerCase();
			cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*", (request) => {
				if (JSON.parse(request.query.filters).query === query) request.alias = "searchById";
			});
			cy.get(".paperless-toolbar .search-box input").clear().type(query);
			cy.wait("@searchById").then(({ response }) => {
				expect(response.statusCode).to.eq(200);
				expect(response.body.message.items.map((row) => row.document)).to.deep.equal([id]);
			});
			cy.contains(".paperless-card .doc-title", title).click();
			cy.get(revision).should("contain", "Effective Revision");
			cy.location("search").should("contain", "document=" + id);
		});
	});

	it("uses a linked file as the original and keeps it when the picker is cancelled", () => {
		const contents = "DMS-LOCAL-DEMO linked working revision " + Date.now();
		newDraft("DMS-LOCAL-DEMO linked file " + Date.now(), archive, fixture.project);
		cy.get(sidebar).find('button[data-action="submit"]').click();
		cy.get(revision).should("contain", "Effective Revision");
		cy.get(sidebar).find('[data-action="new-revision"]').click();

		const name = "dms-linked-original.txt";
		cy.intercept("GET", "**/assets/" + name, {
			headers: { "Content-Type": "text/plain" }, body: contents,
		}).as("linkedFile");
		const choose = '.modal:visible [data-fieldname="choose_original"] button';
		cy.get(choose).click();
		cy.contains(".file-uploader button", /^Link$/).click();
		cy.location("origin").then((origin) => {
			cy.get('.modal:visible [data-fieldname="file_url"] input').type(origin + "/assets/" + name);
		});
		cy.contains(".modal:visible .modal-footer button.btn-primary", /^Add$/).click();
		cy.wait("@linkedFile").its("response.statusCode").should("eq", 200);
		cy.get(".file-preview-container").should("contain.text", name);
		confirmUpload();

		const original = '.modal:visible [data-fieldname="original"]';
		cy.get(original).should("contain.text", name);
		cy.get(choose).click();
		cy.window().its("cur_dialog.title").should("eq", "Upload");
		cy.get(uploadModal).find(".btn-modal-close").click();
		cy.get(".modal:has(.file-uploader)").should("not.exist");
		cy.get(original).should("contain.text", name);
		cy.contains(".modal:visible button", /^Save Draft$/).click();
		cy.get(revision).should("contain", "Revision 2 · Draft");
		cy.get(sidebar).find('a[aria-label="Download Original File"]').invoke("attr", "href").then((url) => {
			cy.request(url).its("body").should("eq", contents);
		});
	});

	it("sends a fixed revision to the existing approval queue", () => {
		newDraft("Controlled console " + Date.now(), controlled, fixture.project);
		cy.get(sidebar).find('button[data-action="review"]').click();
		cy.get(revision).should("contain", "Revision 1 · Pending Approval");
		cy.get("#dms-console-revision").invoke("val").then((revisionId) => {
			login(fixture.reviewer || "dms-reviewer-1@example.test");
			visitDesk("/app/dinext-document-revision/" + revisionId);
			cy.contains("Download Original").should("be.visible");
			cy.request(api + "read_revision?revision=" + encodeURIComponent(revisionId)).its("status").should("eq", 200);
		});
	});
});
