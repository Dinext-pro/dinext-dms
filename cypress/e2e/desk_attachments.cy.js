import { loginDeskSession, selectDeskLink, selectUploadFiles, visitDesk } from "../support/desk";

const data = () => Cypress.env("dmsDeskAttachments");
const editor = "dms-editor@example.test";
const reader = "dms-reader@example.test";
const consolePath = "/app/document-management-console";
const sidebar = ".form-attachments:visible";
const row = (document) => sidebar + ' .dms-attachment-row[data-document="' + document + '"]';

function showProject(user) {
	loginDeskSession(user);
	visitDesk("/app/project/" + encodeURIComponent(data().project));
}

function chooseAttachmentAction(label) {
	cy.get(sidebar + ' button[aria-label="Add DMS Document"]').click();
	cy.contains(sidebar + " .dropdown-menu.show button", label).click();
}

describe("DMS documents in the standard attachment sidebar", () => {
	beforeEach(() => expect(data(), "synthetic DMS attachment fixture").to.be.an("object"));

	it("opens linked File records at the exact document revision and leaves ordinary files in Desk", () => {
		const sample = data();
		loginDeskSession("Administrator");
		cy.intercept("GET", "**/api/method/dinext_dms.desk_attachments.resolve_file*").as("resolveFile");
		visitDesk("/app/file/" + sample.file);
		cy.wait("@resolveFile").its("response.body.message").should("deep.equal", {
			document: sample.document, revision: sample.revision,
		});
		cy.location("pathname").should("eq", consolePath);
		cy.get("#dms-console-revision").should("have.value", sample.revision);

		visitDesk("/app/file/" + sample.nativeFile);
		cy.wait("@resolveFile").its("response.body.message").should("deep.equal", {
			document: sample.nativeDocument, revision: sample.nativeVersion,
		});
		cy.location("pathname").should("eq", consolePath);
		cy.get(".paperless-sidebar h4").should("contain.text", sample.nativeTitle);

		visitDesk("/app/file/" + sample.ordinary);
		cy.wait("@resolveFile").its("response.body").should("not.have.property", "message");
		cy.location("pathname").should("eq", "/app/file/" + sample.ordinary);
	});

	it("previews the generated Office PDF and keeps native attachments usable in both themes", () => {
		const sample = data();
		loginDeskSession(reader);
		cy.request("/api/method/frappe.desk.form.load.get_docinfo?" + new URLSearchParams({
			doctype: "Project", name: sample.project,
		})).its("body.docinfo.dms_attachments").should((context) => {
			expect(context.can_attach).to.equal(false);
			expect(context.can_create).to.equal(false);
			expect(context.items.find(({ document }) => document === sample.document).revision).to.equal(sample.revision);
			expect(JSON.stringify(context)).not.to.include(sample.draft);
		});
		showProject("Administrator");
		cy.get(row(sample.document)).should("have.length", 1).and("contain.text", sample.title);
		cy.get(row(sample.indirect)).should("be.visible");
		cy.get(sidebar + ' a[href="/app/file/' + sample.file + '"]').should("not.exist");
		cy.get(sidebar + ' a[href="/app/file/' + sample.ordinary + '"]').should("be.visible");

		for (const theme of ["light", "dark"]) {
			cy.window().then((win) => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			cy.get(row(sample.document)).find("button.preview-btn").click();
			cy.get(".modal.show iframe.resizable-preview").should("be.visible").invoke("attr", "src").then((src) => {
				const url = new URL(src);
				expect(url.searchParams.get("revision")).to.eq(sample.revision);
				expect(url.searchParams.get("representation")).to.eq("preview");
				cy.request({ url: url.href, encoding: "binary" }).then((response) => {
					expect(response.headers["content-type"]).to.match(/^application\/pdf/);
					expect(response.body).to.match(/^%PDF-/);
				});
			});
			cy.contains(".modal.show button", /^Close$/).click();
		}
		cy.contains(sidebar + " .attachment-row", sample.ordinaryName).find(".preview-btn").click();
		cy.get(".modal.show .preview-area, .modal.show code.hljs").should("contain.text", sample.ordinaryContent);
		cy.contains(".modal.show button", /^Close$/).click();
		cy.window().then((win) => cy.stub(win, "open").as("openDocument"));
		cy.contains(".timeline-item a", sample.title).click();
		cy.get("@openDocument").should("have.been.calledWith", consolePath + "?" +
			new URLSearchParams({ document: sample.document, revision: sample.revision }));
		cy.get(row(sample.document)).find("a").click();
		cy.location("pathname").should("eq", consolePath);
		cy.get("#dms-console-revision").should("have.value", sample.revision);
	});

	it("keeps DMS and ordinary attachment actions after returning from the console", () => {
		const sample = data();
		const project = "/app/project/" + encodeURIComponent(sample.project);
		const menu = sidebar + ' button[aria-label="Add DMS Document"]';
		showProject("Administrator");
		cy.get(menu).should("be.visible");
		cy.get(row(sample.document)).find("a").click();
		cy.location("pathname").should("eq", consolePath);
		cy.get("#dms-console-revision").should("have.value", sample.revision);

		cy.go("back");
		cy.location("pathname").should("eq", project);
		cy.get(row(sample.document)).should("be.visible").find('[aria-label="Detach DMS Document"]').should("be.visible");
		cy.get(row(sample.indirect)).should("be.visible");
		cy.get(menu).click();
		cy.contains(sidebar + " .dropdown-menu.show button", "New DMS Document").should("be.visible");
		cy.contains(sidebar + " .dropdown-menu.show button", "Attach Existing Document").should("be.visible");
		cy.get(menu).click();

		cy.get(row(sample.document)).find("button.preview-btn").click();
		cy.get(".modal.show iframe.resizable-preview").should("be.visible")
			.and("have.attr", "src").and("include", "revision=" + sample.revision);
		cy.contains(".modal.show button", /^Close$/).click();
		cy.contains(sidebar + " .attachment-row", sample.ordinaryName).find(".preview-btn").click();
		cy.get(".modal.show code.hljs").should("contain.text", sample.ordinaryContent);
		cy.contains(".modal.show button", /^Close$/).click();

		cy.go("forward");
		cy.location("pathname").should("eq", consolePath);
		cy.get("#dms-console-revision").should("have.value", sample.revision);
		cy.go("back");
		cy.location("pathname").should("eq", project);
		cy.get(row(sample.document)).should("have.length", 1);
		cy.get(menu).should("have.length", 1).and("be.visible");
	});

	it("creates, detaches and reattaches a new DMS document on the current form", () => {
		const sample = data();
		const path = "/app/note/" + encodeURIComponent(sample.note);
		loginDeskSession(editor);
		visitDesk(path);
		cy.get(sidebar).should("be.visible");
		cy.get("body").then(($body) => {
			// Frappe may report the optional Kanban lookup when Note metadata is first loaded.
			const warning = $body.find(".modal.show").filter((_, modal) =>
				modal.textContent.includes("does not have doctype access via role permission for document Kanban Board"));
			if (warning.length) {
				cy.window().should((win) => expect(win.cur_dialog?.$wrapper[0]).to.equal(warning[0]));
				cy.wrap(warning.find(".btn-modal-close")).click();
				cy.wrap(warning).should("not.be.visible");
			}
		});
		chooseAttachmentAction("New DMS Document");
		cy.get('.modal.show input[data-fieldname="title"]').type("DMS-LOCAL-DEMO sidebar upload " + Date.now());
		cy.get('.modal.show select[data-fieldname="category"]').select(sample.category);
		cy.get('.modal.show select[data-fieldname="company"]').select(sample.company);
		cy.contains('.modal.show [data-fieldname="choose_original"] button', /^Upload$/).click();
		selectUploadFiles({ contents: Cypress.Buffer.from("Uploaded from a Project sidebar"), fileName: "sidebar.txt" });
		cy.intercept("POST", "**/api/method/dinext_dms.api.ingest").as("created");
		cy.contains(".modal.show button", /^Save Draft$/).click();

		cy.wait("@created").then(({ response }) => {
			expect(response.statusCode).to.eq(200);
			const document = response.body.message.document;
			cy.location("pathname").should("eq", path);
			cy.get(row(document)).find('[aria-label="Detach DMS Document"]').click();
			cy.contains(".modal.show button", /^Yes$/).click();
			cy.get(row(document)).should("not.exist");

			chooseAttachmentAction("Attach Existing Document");
			selectDeskLink('.modal.show [data-fieldname="document"]', document);
			cy.contains(".modal.show button", /^Attach$/).click();
			cy.get(row(document)).should("be.visible");
			visitDesk(path);
			cy.get(row(document)).should("be.visible");
		});
	});
});
