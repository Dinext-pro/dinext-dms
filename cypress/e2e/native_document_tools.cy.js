import { login, selectDeskLink, visitDesk } from "../support/desk";

const base = "/app/document-management-console";
const fixtures = Cypress.env("dmsNativeTools") || {};
const docLink = (test) => base + "?document=" + encodeURIComponent(test.document);

function tools(action) {
	cy.get(".paperless-toolbar .search-box input").focus();
	cy.get(".paperless-toolbar").should("have.attr", "data-dms-search-open", "true");
	cy.get("button[aria-label='Document Tools']").click();
	cy.get(`[data-dms-tool="${action}"]`).click();
}

describe("Native document tools in Dinext DMS", () => {
	beforeEach(() => {
		expect(fixtures.archive, "native tools fixture").to.exist;
		login("Administrator");
	});

	it("downloads the selected sealed revision in a ZIP and imports it as a draft", () => {
		const sample = fixtures.archive;
		cy.intercept("POST", "**/api/method/dinext_dms.portability.export_package").as("exportZip");
		visitDesk(docLink(sample));
		cy.get("[data-action='archive-export']").click();
		cy.wait("@exportZip").then(({ response }) => {
			expect(response.statusCode).to.eq(200);
			return cy.request({ url: response.body.message.download_url, encoding: "binary", log: false })
				.its("body")
				.then((archive) => Cypress.Buffer.from(archive, "binary"));
		}).then((archive) => {
			tools("import");
			cy.get("input[aria-label='ZIP archive']").selectFile({
				contents: archive, fileName: "synthetic-documents.zip", mimeType: "application/zip",
			});
			cy.contains("button", "Preview ZIP").click();
			cy.contains(".modal-title", "Map ZIP documents").should("be.visible");
			cy.get(".modal.show [data-fieldname='category'] select").select(sample.category);
			cy.get(".modal.show [data-fieldname='company'] select").select(sample.company);
			selectDeskLink(".modal.show [data-fieldname='primary_doctype']", "Project");
			selectDeskLink(".modal.show [data-fieldname='primary_name']", sample.project);
			cy.get(".modal.show select[aria-label='Revision']").select(1);
			cy.get(".modal.show select[aria-label='Revision']").should(($revision) => {
				expect($revision.val(), "selected revision").to.be.a("string").and.not.be.empty;
			});
			cy.window().should((win) => {
				const dialog = win.frappe.ui.open_dialogs.find((item) => item.title === "Map ZIP documents");
				const fields = dialog?.get_values();
				expect(fields, "destination confirmed by Desk").to.include({
					category: sample.category, company: sample.company, primary_name: sample.project,
				});
			});

			cy.intercept("POST", "**/api/method/dinext_dms.portability.confirm_import").as("importZip");
			cy.contains("button", "Import Selected Versions").click();
			cy.wait("@importZip").its("response.statusCode").should("eq", 200);
			cy.get("#dms-console-revision option:checked").should("contain", "Draft");
		});
	});

	it("moves a document to trash from the redirected Document route and restores its revision", () => {
		const sample = fixtures.trash;
		cy.intercept("POST", "**/api/method/dinext_dms.trash.move_to_trash").as("trashDocument");
		visitDesk("/app/document/" + sample.document + "?" + new URLSearchParams({ revision: sample.revision }));
		cy.get("#dms-console-revision").should("have.value", sample.revision);
		cy.get(".paperless-sidebar [data-action='trash']").click();
		cy.get(".modal:visible").contains("button", "Yes").click();
		cy.wait("@trashDocument").its("response.statusCode").should("eq", 200);
		cy.location("pathname").should("eq", base);
		cy.get(".paperless-sidebar").should("not.exist");
		visitDesk(base);
		tools("trash");
		cy.get(".paperless-toolbar .search-box input").type(sample.title);
		cy.contains(".paperless-card, .paperless-list-card, .paperless-table tr", sample.title).click();
		cy.intercept("POST", "**/api/method/dinext_dms.trash.restore").as("restoreDocument");
		cy.contains(".modal:visible button", "Restore").click();
		cy.wait("@restoreDocument").its("response.statusCode").should("eq", 200);
		tools("trash");
		visitDesk(docLink(sample));
		cy.get("#dms-console-revision").should("have.value", sample.revision);
	});

	it("runs semantic search from the existing query field", () => {
		const sample = fixtures.archive;
		cy.intercept("GET", "**/api/method/dinext_dms.console.semantic_documents*", {
			message: { items: [{ name: sample.revision, document: sample.document, title: sample.title,
				sealed_at: "2026-11-25", state: "Registered" }], next: null },
		}).as("semanticRequest");
		visitDesk(base);
		cy.get("[data-dms-tool=semantic]").click().should("have.attr", "aria-pressed", "true");
		cy.get(".paperless-toolbar .search-box input").type("a paraphrase for the test document");
		cy.wait("@semanticRequest");
		cy.contains(".doc-title", sample.title).click();
		cy.get("#dms-console-revision").should("have.value", sample.revision);
	});

	it("opens the native chat for the selected revision and renders an exact citation", () => {
		const sample = fixtures.archive;
		cy.intercept("POST", "**/api/method/dinext_dms.chat.open_session").as("openChat");
		cy.intercept("POST", "**/api/method/dinext_dms.chat.get_session").as("loadChat");
		cy.intercept("POST", "**/api/method/dinext_dms.chat.ask_question", {
			message: { user_message: "cypress-user-message", message: "cypress-answer" },
		}).as("question");
		cy.intercept("POST", "**/api/method/dinext_dms.chat.get_message", {
			message: {
				name: "cypress-answer", status: "Completed", role: "assistant", content: "Synthetic answer",
				references: [{ document: sample.document, revision: sample.revision,
					title: sample.title, version: 1, page: 1, excerpt: "Synthetic evidence" }],
			},
		}).as("answer");
		visitDesk(docLink(sample));
		cy.get("button[data-action='chat']").click();
		cy.wait("@openChat").its("response.statusCode").should("eq", 200);
		cy.location("pathname").should("match", /\/app\/document-chat\/dinext\/.+/);
		cy.wait("@loadChat").its("response.statusCode").should("eq", 200);
		cy.get("#chat-input").should("be.enabled").type("What is in this synthetic document?");
		cy.get("#btn-send-chat").click();
		cy.wait("@question");
		cy.wait("@answer");
		cy.get("#chat-messages").should("contain", "Synthetic answer")
			.find(".source-card").should("have.attr", "href",
				"/app/dinext-document-revision/" + encodeURIComponent(sample.revision));
	});
});
