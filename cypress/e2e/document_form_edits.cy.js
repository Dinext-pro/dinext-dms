import { loginDeskSession, selectDeskLink, visitDesk } from "../support/desk";
import { editor, data, picker, commands, drawer, form, consoleUrl, openNative } from "../support/document_form";

describe("Editing managed documents in Desk", () => {
	it("saves an edit in the form and registers the draft in the console", () => {
		const {registerDocument: id, registerRevision: revision} = data();
		openNative(editor, id, revision);
		cy.get(commands + ' [data-action="quick-edit"]').click();
		cy.get('.modal.show [data-fieldname="review_date"] input').click();
		cy.get(".datepicker--cell-day.-current-:visible").click();
		cy.window().then((win) => cy.wrap(win.frappe.datetime.str_to_user(win.frappe.datetime.get_today())).as("reviewDate"));
		cy.get(".modal.show .btn-primary").contains("Save").click();
		cy.get(".modal.show").should("not.exist");
		visitDesk(consoleUrl(id, revision));
		cy.get("@reviewDate").then((date) => cy.get(".paperless-sidebar").should("contain.text", date));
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

	it("writes a tag and a pinned reference from the form and reads both back in the console", () => {
		const {document: id, v1, tag, note} = data();
		openNative(editor, id, v1);
		cy.get(commands + ' [data-action="edit-tags"]').click();
		cy.get('.modal.show .multiselect-list > [data-toggle="dropdown"]').click();
		cy.get(".modal.show .dropdown-input-wrapper input").then(($input) => {
			if (!$input.prop("disabled")) cy.wrap($input).type(tag);
		});
		cy.contains(".modal.show .selectable-item", tag).click();
		cy.get(".modal.show .modal-header").click();
		cy.get(".modal.show .modal-footer").contains("button", "Save").click();
		cy.get(".dms-form-properties").should("contain.text", tag);
		cy.get(commands + ' [data-action="reference"]').click();
		selectDeskLink('.modal.show [data-fieldname="target_doctype"]', "Note");
		selectDeskLink('.modal.show [data-fieldname="target_name"]', note);
		cy.get('.modal.show select[data-fieldname="revision"]').select(v1);
		cy.get(".modal.show .modal-footer").contains("button", "Add Reference").click();
		cy.get(".dms-form-properties").contains("a", note).should("have.attr", "href");
		visitDesk(consoleUrl(id, v1));
		cy.get(".paperless-sidebar").should("contain.text", tag).and("contain.text", note);
	});

	it("creates a managed document from the native list and opens its draft in both views", () => {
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
		cy.location("pathname").should("match", /\/app\/document\/DOC-/);
		cy.get(picker + " option:checked").should("contain.text", "Draft");
		cy.window().then((win) => {
			const id = win.cur_frm.doc.name;
			cy.get(picker).invoke("val").then((revision) => {
				visitDesk(consoleUrl(id, revision));
				cy.get(".paperless-sidebar h4").should("have.text", title);
				cy.get("#dms-console-revision").should("have.value", revision);
			});
		});
	});
});
