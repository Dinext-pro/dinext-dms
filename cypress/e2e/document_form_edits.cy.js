import { loginDeskSession, selectDeskLink, visitDesk } from "../support/desk";
import { editor, data, picker, commands, drawer, form, consoleUrl, openNative } from "../support/document_form";

describe("Editing managed documents in Desk", () => {
	it("saves metadata and registers the draft from the redirected Document route", () => {
		const {registerDocument: id, registerRevision: revision} = data();
		openNative(editor, id, revision);
		cy.get(commands + ' [data-action="edit"]').click();
		cy.get('.dms-document-editor.show [role="tab"][data-fieldname="tab_details"]').click();
		const field = '.dms-document-editor.show input[data-fieldname="review_date"]';
		cy.window().then((win) => cy.wrap(win.frappe.datetime.str_to_user(win.frappe.datetime.get_today())).as("reviewDate"));
		cy.get(field).click();
		cy.get('.datepicker.active [data-action="today"]').click();
		cy.get("@reviewDate").then((date) => cy.get(field).should("have.value", date));
		cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("editDocument");
		cy.get(".modal.show .btn-primary").contains("Save").click();
		cy.wait("@editDocument").its("response.statusCode").should("eq", 200);
		cy.get(".modal.show").should("not.exist");
		visitDesk(consoleUrl(id, revision));
		cy.get('.dms-card-layout [role="tab"][data-fieldname="tab_details"]').click();
		cy.get("@reviewDate").then((date) => cy.get('.dms-card-layout [data-fieldname="review_date"]').should("contain.text", date));
		cy.get(drawer + ' [data-action="register"]').click();
		cy.get("#dms-console-revision option:checked").should("contain.text","Registered");
		visitDesk(form(id, revision));
		cy.get(picker + " option:checked").should("contain.text", "Registered");
		cy.get(commands + ' [data-action="register"]').should("not.exist");
		cy.get(commands + ' [data-action="new-revision"]').click();
		cy.get('.modal.show input[data-fieldname="reuse_original"]').check();
		cy.get(".modal.show .modal-footer").contains("button", "Save Draft").click();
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
		const {document: id, v1, tag, note} = data();
		openNative(editor, id, v1);
		cy.get(commands + ' [data-action="edit-tags"]').click();
		cy.get('.modal.show .multiselect-list > [data-toggle="dropdown"]').click();
		cy.contains(".modal.show .selectable-item", tag).click();
		cy.get(".modal.show .modal-header").click();
		cy.get(".modal.show .modal-footer").contains("button", "Save").click();
		cy.get('.dms-card-layout [role="tab"][data-fieldname="tab_details"]').click();
		cy.get('.dms-card-layout [data-fieldname="tags"]').should("contain.text", tag);
		cy.get(commands + ' [data-action="reference"]').click();
		selectDeskLink('.modal.show [data-fieldname="target_doctype"]', "Note");
		selectDeskLink('.modal.show [data-fieldname="target_name"]', note);
		cy.get('.modal.show select[data-fieldname="revision"]').select(v1);
		cy.get(".modal.show .modal-footer").contains("button", "Add Reference").click();
		visitDesk(consoleUrl(id, v1));
		cy.get('.dms-card-layout [role="tab"][data-fieldname="tab_details"]').click();
		cy.get('.dms-card-layout [data-fieldname="tags"]').should("contain.text", tag);
		cy.get(".paperless-sidebar").contains("a", note).should("have.attr", "href");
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
		cy.get('.modal.show input[type="file"]').selectFile({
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
});
