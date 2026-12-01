import { confirmUpload, loginDeskSession, selectDeskLink, selectUploadFiles, visitDesk } from "../support/desk";
import { editor, data, picker, commands, drawer, form, consoleUrl, openNative } from "../support/document_form";

describe("Editing managed documents in Desk", () => {
	it("saves metadata and registers the draft from the redirected Document route", () => {
		const {registerDocument: id, registerRevision: revision} = data();
		openNative(editor, id, revision);
		cy.get(commands + ' [data-action="edit"]').click();
		cy.get('.dms-card-layout [role="tab"][data-fieldname="tab_details"]').click();
		const field = '.dms-card-layout input[data-fieldname="review_date"]';
		cy.window().then((win) => cy.wrap(win.frappe.datetime.str_to_user(win.frappe.datetime.get_today())).as("reviewDate"));
		cy.get(field).click();
		cy.get('.datepicker.active [data-action="today"]').click();
		cy.get("@reviewDate").then((date) => cy.get(field).should("have.value", date));
		cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("editDocument");
		cy.get(commands + ' [data-action="save-edit"]').click();
		cy.wait("@editDocument").its("response.statusCode").should("eq", 200);
		cy.get(".modal.show").should("not.exist");
		visitDesk(consoleUrl(id, revision));
		cy.get('.dms-card-layout [role="tab"][data-fieldname="tab_details"]').click();
		cy.get("@reviewDate").then((date) => cy.get('.dms-card-layout [data-fieldname="review_date"]').should("contain.text", date));
		cy.get(drawer + ' [data-action="submit"]').click();
		cy.get("#dms-console-revision option:checked").should("contain.text","Submitted");
		visitDesk(form(id, revision));
		cy.get(picker + " option:checked").should("contain.text", "Submitted");
		cy.get(commands + ' [data-action="submit"]').should("not.exist");
		cy.get(commands + ' [data-action="new-revision"]').click();
		selectUploadFiles({
			contents: Cypress.Buffer.from("Synthetic replacement from the document form"),
			fileName: "form-revision.txt",
		});
		cy.get(picker + " option:checked").should("contain.text", "Revision 2").and("contain.text", "Draft");
		cy.get(picker).invoke("val").then((draft) => {
			visitDesk(consoleUrl(id, draft));
			cy.get("#dms-console-revision").should("have.value", draft);
			cy.get(drawer + ' [data-action="discard"]').click();
			cy.contains(".modal:visible button", /^Yes$/).click();
			cy.get("#dms-console-revision").should("have.value", revision);
		});
		visitDesk(form(id));
		cy.get(picker + " option").should("have.length", 2);
		cy.get(picker).should("have.value", revision).and("contain.text", "Withdrawn");
	});

	it("writes a tag and a pinned reference and reloads them from the console", () => {
		const {document: id, v1, tag, project} = data();
		openNative(editor, id, v1);
		cy.get(commands + ' [data-action="edit-tags"]').click();
		cy.get('.modal.show .multiselect-list > [data-toggle="dropdown"]').click();
		cy.contains(".modal.show .selectable-item", tag).click();
		cy.get(".modal.show .modal-header").click();
		cy.get(".modal.show .modal-footer").contains("button", "Save").click();
		cy.get('.dms-card-layout [role="tab"][data-fieldname="tab_details"]').click();
		cy.get('.managed-sidebar .dms-sidebar-tags').should("contain.text", tag);
		cy.get(commands + ' [data-action="reference"]').click();
		selectDeskLink('.modal.show [data-fieldname="target_doctype"]', "Project");
		selectDeskLink('.modal.show [data-fieldname="target_name"]', project);
		cy.get('.modal.show select[data-fieldname="revision"]').select(v1);
		cy.get(".modal.show .modal-footer").contains("button", "Add Reference").click();
		visitDesk(consoleUrl(id, v1));
		cy.get('.dms-card-layout [role="tab"][data-fieldname="tab_details"]').click();
		cy.get('.managed-sidebar .dms-sidebar-tags').should("contain.text", tag);
		cy.get(".managed-sidebar .dms-sidebar-relations").contains("a", project).should("have.attr", "href");
	});

	it("creates a managed document in the console from the native list", () => {
		const title = "DMS-LOCAL-DEMO Desk upload " + Date.now();
		loginDeskSession(editor);
		visitDesk("/app/document");
		cy.contains(".page-head:visible button, .page-head:visible a", "New DMS Document").click();
		cy.get('.modal.show input[data-fieldname="title"]').type(title);
		cy.get('.modal.show select[data-fieldname="category"]').select("DMS Acceptance Archive");
		cy.get('.modal.show select[data-fieldname="company"]').select("DMS Acceptance Company");
		selectDeskLink('.modal.show [data-fieldname="primary_doctype"]', "Project");
		selectDeskLink('.modal.show [data-fieldname="primary_name"]', data().project);
		cy.contains('.modal.show [data-fieldname="choose_original"] button', /^Upload$/).click();
		selectUploadFiles({
			contents: Cypress.Buffer.from("DMS-LOCAL-DEMO native Desk form upload"), fileName: "desk-upload.txt",
		});
		cy.contains(".modal.show .modal-footer button", /^Save Draft$/).click();
		cy.location("pathname").should("eq", "/app/document-management-console");
		cy.get(picker + " option:checked").should("contain.text", "Draft");
		cy.location("search").then((query) => {
			const url = new URLSearchParams(query);
			const revision = url.get("revision");
			expect(url.get("document")).to.match(/^DOC-/);
			expect(revision).to.be.ok;
			visitDesk(form(url.get("document"), revision));
			cy.get(".paperless-sidebar h4").should("have.text", title);
			cy.get(picker).should("have.value", revision);
		});
	});

	it("uploads a camera image from Quick Upload and adds a native version", () => {
		loginDeskSession("Administrator");
		visitDesk("/app/document");
		cy.contains(".page-head:visible button", "Quick Upload").click();
		cy.location("pathname").should("eq", "/app/document-management-console");
		cy.window().then((win) => {
			const canvas = win.document.createElement("canvas");
			canvas.width = 64;
			canvas.height = 64;
			const context = canvas.getContext("2d");
			context.fillStyle = "#335588";
			context.fillRect(0, 0, 64, 64);
			cy.stub(win.navigator.mediaDevices, "getUserMedia").callsFake(() => {
				const stream = canvas.captureStream(10);
				context.fillRect(0, 0, 64, 64);
				return Promise.resolve(stream);
			});
		});
		cy.contains(".pc-modal button", /^Upload$/).click();
		cy.contains(".file-uploader button", /^Camera$/).click();
		cy.get(".frappe-capture video").should(($video) => {
			expect($video[0].videoWidth, "synthetic camera frame").to.equal(64);
		});
		cy.contains(".modal:visible button", /^Take Photo$/).click();
		cy.contains(".modal:visible button", /^Preview$/).click();
		cy.get(".fc-preview-container img").should("be.visible")
			.and("have.attr", "src").and("match", /^data:image\/png;base64,iVBORw0KGgo/);
		cy.contains(".modal:visible button", /^Submit$/).click();
		cy.get(".file-preview-container").should("contain.text", "capture_");
		confirmUpload();
		const title = "DMS-LOCAL-DEMO camera " + Date.now();
		cy.get('.pc-modal input[placeholder="Document Title"]').clear().type(title);
		cy.contains(".pc-modal button", "Upload & Save").click();
		cy.contains(".desk-alert", "Document uploaded successfully").should("be.visible");
		cy.request({
			url: "/api/resource/Document",
			qs: { fields: JSON.stringify(["name"]), filters: JSON.stringify([["title", "=", title]]) },
		}).its("body.data").should("have.length", 1).then(([document]) => visitDesk(form(document.name)));
		cy.get(".paperless-sidebar h4").should("contain.text", title);
		cy.contains(commands + " button", "Upload New Version").click();
		selectUploadFiles({
			contents: Cypress.Buffer.from("DMS-LOCAL-DEMO native version"), fileName: "native-version.txt",
		});
		cy.get(".modal.show textarea[data-fieldname='change_log']").clear().type("Synthetic version notes");
		cy.intercept("POST", "**/api/method/upload_file").as("nativeUpload");
		cy.contains(".modal.show button", /^Submit$/).click();
		cy.wait("@nativeUpload").then(({ response }) => {
			expect(response.statusCode).to.eq(200);
			expect(response.body.message.version_name).to.be.a("string").and.not.be.empty;
		});
		cy.get(".paperless-sidebar h4").should("contain.text", title);
	});
});
