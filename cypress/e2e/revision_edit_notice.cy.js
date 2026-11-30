import { loginDeskSession, visitDesk } from "../support/desk";
import { consoleUrl, data, editor, picker } from "../support/document_form";

const sidebar = ".paperless-sidebar";
const action = name => sidebar + ' [data-action="' + name + '"]';
const tab = name => sidebar + ' .dms-card-layout [role=tab][data-fieldname="' + name + '"]';
const description = sidebar + ' .dms-card-layout [data-fieldname="description"] .ql-editor[contenteditable="true"]';
const notice = sidebar + " .dms-new-revision-notice";
const message = "Saving these changes will create a new draft revision.";

function openSubmittedFixture() {
	loginDeskSession(editor);
	cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*", { message: { items: [], next: null } });
	visitDesk("/app/document-management-console");
	cy.window().then({ timeout: 90000 }, async win => {
		const form = new win.FormData();
		const title = "DMS-LOCAL-DEMO Revision edit notice " + win.crypto.randomUUID();
		for (const [key, value] of Object.entries({
			title, operation_id: win.crypto.randomUUID(), company: "DMS Acceptance Company",
			category: "DMS Acceptance Archive", primary_doctype: "Project", primary_name: data().project,
		})) {
			form.append(key, value);
		}
		form.append("file", new win.Blob([title], { type: "text/plain" }), "revision-edit-notice.txt");
		const uploaded = await win.fetch("/api/method/dinext_dms.api.ingest", {
			method: "POST", headers: { "X-Frappe-CSRF-Token": win.frappe.csrf_token }, body: form,
		});
		expect(uploaded.ok, "synthetic file upload").to.equal(true);
		const { message: draft } = await uploaded.json();
		const { message: submitted } = await win.frappe.call("dinext_dms.api.submit_revision", {
			revision: draft.name, operation_id: win.crypto.randomUUID(),
		});
		expect(submitted.state).to.equal("Submitted");
		return submitted;
	}).as("submitted").then(({ document, name }) => {
		visitDesk(consoleUrl(document, name));
		cy.get(picker).should("have.value", name);
	});
}

function editTab(name) {
	cy.get(action("edit")).click();
	cy.get(tab(name)).click();
	cy.get(action("save-edit")).should("be.enabled");
}

describe("Notice when editing a submitted DMS revision", () => {
	for (const [width, theme] of [[1440, "light"], [390, "dark"]]) {
		it("warns only for changes saved to a new draft at " + width + "px in " + theme + " Desk", () => {
			cy.viewport(width, 900);
			openSubmittedFixture();
			cy.window().then(win => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("saveDocument");

			editTab("tab_details");
			const date = sidebar + ' input[data-fieldname="review_date"]';
			cy.get(date).click();
			cy.get('.datepicker.active [data-action="today"]').click();
			cy.get(date).should("not.have.value", "");
			cy.get(notice).should("not.exist");
			cy.get(action("save-edit")).click();
			cy.wait("@saveDocument").then(({ response }) => {
				expect(response.statusCode).to.eq(200);
				cy.get("@submitted").its("name").should("eq", response.body.message.revision);
			});

			editTab("tab_ocr");
			const ocr = sidebar + ' textarea[data-fieldname="ocr_content"]';
			const correctedOcr = "DMS-LOCAL-DEMO corrected OCR";
			cy.get(ocr).clear().type(correctedOcr).blur();
			cy.get(notice).should("not.exist");
			cy.get(action("save-edit")).click();
			cy.wait("@saveDocument").then(({ response }) => {
				expect(response.statusCode).to.eq(200);
				cy.get("@submitted").its("name").should("eq", response.body.message.revision);
			});
			cy.get(tab("tab_ocr")).click();
			cy.get(sidebar + ' [data-fieldname="ocr_content"] .control-value').should("contain.text", correctedOcr);
			cy.get(picker).find("option").should("have.length", 1);

			editTab("tab_notes");
			cy.get(notice).should("not.exist");
			cy.get(description).type("DMS-LOCAL-DEMO draft description");
			cy.get(notice).should("be.visible").and("have.text", message);
			cy.get(tab("tab_details")).click();
			cy.get(notice).should("be.visible");
			cy.get(tab("tab_notes")).click();
			cy.get(description).clear();
			cy.get(notice).should("not.exist");

			cy.get(description).type("DMS-LOCAL-DEMO cancelled description");
			cy.get(notice).should("be.visible");
			cy.get(action("cancel-edit")).click();
			cy.get(notice).should("not.exist");
			cy.get(picker).find("option").should("have.length", 1);

			editTab("tab_notes");
			cy.get(description).type("DMS-LOCAL-DEMO saved description");
			cy.get(notice).should("be.visible");
			cy.document().should(doc => {
				expect(doc.documentElement.scrollWidth).to.be.at.most(doc.documentElement.clientWidth + 1);
			});
			cy.get(action("save-edit")).click();
			cy.wait("@saveDocument").then(({ response }) => {
				expect(response.statusCode).to.eq(200);
				cy.get("@submitted").its("name").should("not.eq", response.body.message.revision);
				cy.get(picker).should("have.value", response.body.message.revision);
			});
			cy.get(picker + " option:checked").should("contain.text", "Draft");
			cy.get(notice).should("not.exist");
			editTab("tab_notes");
			cy.get(description).should("have.text", "DMS-LOCAL-DEMO saved description").type(" working edit");
			cy.get(notice).should("not.exist");
			cy.get(action("cancel-edit")).click();
		});
	}
});
