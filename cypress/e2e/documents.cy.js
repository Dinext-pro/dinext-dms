import { confirmUpload, login, selectDeskLink, selectUploadFiles, uploadModal, visitDesk, prepareReviewRequest } from "../support/desk";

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
			selectDeskLink(type, "Customer");
			cy.get(record).find("input").should("be.visible").and("have.value", "");
			cy.window().should((win) => {
				expect(win.cur_dialog.get_value("primary_doctype")).to.eq("Customer");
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

	it("opens Upload directly, cancels, and creates a draft from a linked file", () => {
		const contents = "DMS-LOCAL-DEMO linked working revision " + Date.now();
		newDraft("DMS-LOCAL-DEMO linked file " + Date.now(), archive, fixture.project);
		cy.get(sidebar).find('button[data-action="submit"]').click();
		cy.get(revision).should("contain", "Effective Revision");
		const newRevision = sidebar + ' [data-action="new-revision"]';
		cy.intercept("POST", api + "ingest").as("saveRevision");
		cy.get(newRevision).click();
		cy.window().should(win => {
			expect(win.cur_dialog?.display).to.equal(true);
			expect(win.cur_dialog.$wrapper.is(uploadModal)).to.equal(true);
		});
		cy.get(uploadModal).find(".btn-modal-close").click();
		cy.get(".modal:has(.file-uploader)").should("not.exist");
		cy.get("@saveRevision.all").should("have.length", 0);
		cy.get(revision).should("contain", "Effective Revision");
		cy.get(newRevision).click();

		const name = "dms-linked-original.txt";
		cy.intercept("GET", "**/assets/" + name, {
			headers: { "Content-Type": "text/plain" }, body: contents,
		}).as("linkedFile");
		cy.contains(uploadModal + " button", /^Link$/).click();
		cy.contains(".modal:visible button", /^Save Draft$/).should("not.exist");
		cy.location("origin").then((origin) => {
			cy.get('.modal:visible [data-fieldname="file_url"] input').type(origin + "/assets/" + name);
		});
		cy.contains(".modal:visible .modal-footer button.btn-primary", /^Add$/).click();
		cy.wait("@linkedFile").its("response.statusCode").should("eq", 200);
		cy.get(".file-preview-container").should("contain.text", name);
		confirmUpload();

		cy.wait("@saveRevision").then(({ response }) => {
			expect(response.statusCode).to.eq(200);
			const draft = response.body.message;
			expect(draft.document_number).to.eq(draft.document);
		});
		cy.contains("#dms-console-revision option", /Revision 1 · Submitted.*· Effective Revision$/).should("exist");
		cy.get(revision).should("contain", "Revision 2 · Draft");
		cy.get(sidebar).find('a[aria-label="Download Original File"]').invoke("attr", "href").then((url) => {
			cy.request(url).its("body").should("eq", contents);
		});
	});

	it("keeps the file while completing an obligatory revision field", () => {
		const title = "DMS-LOCAL-DEMO required revision " + Date.now();
		let category, source;
		login("Administrator");
		visitDesk(consolePath);
		cy.window().then(win => win.frappe.xcall("frappe.client.insert", {
			doc: { doctype: "Document Category", category_name: title },
		})).then(created => {
			category = created;
			login();
			newDraft(title, category.name, fixture.project);
		});
		cy.get("@saveDraft").its("response.body.message").then(message => { source = message; });
		cy.get(sidebar + ' [data-action="submit"]').click();
		cy.get(revision).should("contain", "Revision 1 · Submitted");
		login("Administrator");
		visitDesk(consolePath);
		cy.window().then(win => win.frappe.xcall("frappe.client.save", {
			doc: { ...category, custom_dinext_field_rules: [{ fieldname: "description", required: 1 }] },
		}));
		login();
		cy.then(() => visitDesk(consolePath + "?" + new URLSearchParams({ document: source.document, revision: source.name })));
		cy.intercept("POST", api + "ingest").as("saveRevision");
		cy.get(sidebar + ' [data-action="new-revision"]').click();
		const contents = "Synthetic original with required metadata";
		selectUploadFiles({ contents: Cypress.Buffer.from(contents), fileName: "required-revision.txt" });
		cy.wait("@saveRevision").its("response.body.exc_type").should("eq", "MandatoryError");
		cy.contains(".modal:visible .modal-title", "Document Details").should("be.visible");
		cy.get('.dms-document-editor [role="tab"][data-fieldname="tab_notes"]').click();
		cy.get('.dms-document-editor:visible [data-fieldname="description"] .ql-editor:visible')
			.type("Synthetic required description");
		cy.contains(".dms-document-editor .modal-footer button", /^Save$/).click();
		cy.wait("@saveRevision").its("response.statusCode").should("eq", 200);
		cy.get(revision).should("contain", "Revision 2 · Draft");
		cy.get(sidebar + ' a[data-action="download"]').invoke("attr", "href").then(url => {
			cy.request(url).its("body").should("eq", contents);
		});
	});

	it("sends a fixed revision to the existing approval queue", () => {
		newDraft("Controlled console " + Date.now(), controlled, fixture.project);
		prepareReviewRequest();
		cy.get(sidebar).find('button[data-action="review"]').click();
		cy.get(revision).should("contain", "Revision 1 · Pending Approval");
		cy.get("#dms-console-revision").invoke("val").then((revisionId) => {
			login(fixture.reviewer || "dms-reviewer-1@example.test");
			visitDesk("/app/dinext-document-revision/" + revisionId);
			cy.location("pathname").should("eq", consolePath);
			cy.get("#dms-console-revision").should("have.value", revisionId);
			cy.get(sidebar + ' a[data-action="download"]').should("be.visible").and("have.attr", "href")
				.and("include", "revision=" + encodeURIComponent(revisionId));
			cy.request(api + "read_revision?revision=" + encodeURIComponent(revisionId)).its("status").should("eq", 200);
		});
	});
});
