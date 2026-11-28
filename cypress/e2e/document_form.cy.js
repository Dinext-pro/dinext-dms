import { loginDeskSession, visitDesk } from "../support/desk";
import { editor, reader, data, picker, commands, form, compare } from "../support/document_form";

describe("Managed Document in the native Desk form", () => {
	it("opens a managed document from the native list and renders the same file and commands", () => {
		const {document, v1, title} = data();
		loginDeskSession(reader);
		visitDesk("/app/document");
		cy.window().should((win) => expect(win.cur_list?.method).to.equal("dinext_dms.document_desk.get_list"));
		cy.window().then((win) => win.cur_list.filter_area.add([["Document", "name", "=", document]]));
		cy.get('.list-row-container a[href$="/' + document + '"]').first().click();
		cy.location("pathname").should("eq", form(document));
		cy.get(picker).should("have.value", v1).find("option").should("have.length", 1);
		cy.get(".dms-managed-form .page-title").should("contain.text", title);
		cy.get(".dms-form-preview canvas", {timeout: 60000}).should("be.visible");
		cy.get('.dms-managed-form .frappe-control[data-fieldname="title"] input:visible').should("not.exist");
		cy.get(commands + ' [data-action="download"]').invoke("attr","href").then((url) =>
			cy.request({url, encoding:"binary"}).its("body").should("match", /^%PDF-/));
		compare(reader, document, v1);
	});

	it("switches between the same revisions as the console and withholds a reader's private draft", () => {
		const {document, v1, v2, draftTitle} = data();
		compare(editor, document, v2);
		cy.get(picker).select(v1);
		cy.get(picker).should("have.value", v1);
		cy.get(commands + ' [data-action="download"]').should("have.attr", "href").and("include", v1);
		cy.get(picker).select(v2);
		cy.get(".dms-managed-form .page-title").should("contain.text", draftTitle);
		cy.reload();
		cy.get(picker).should("have.value", v2);
		loginDeskSession(reader);
		cy.request("/api/method/frappe.desk.form.load.getdoc?" + new URLSearchParams({doctype: "Document", name: document}))
			.then(({body}) => {
				expect(body.docs[0].__onload.dinext_document.history.map((r) => r.name)).to.deep.equal([v1]);
				expect(JSON.stringify(body)).not.to.include(v2).and.not.to.include(draftTitle);
			});
		visitDesk(form(document, v2));
		cy.get(".dms-form-card").should("contain.text", "Document is unavailable.");
		cy.get(commands).should("not.exist");
		cy.get(".dms-form-preview canvas").should("not.exist");
	});

	it("keeps the standalone form editable after opening a managed document in the same Desk", () => {
		const {document: id, standalone} = data();
		loginDeskSession("Administrator");
		visitDesk(form(id));
		cy.get(commands + ' [data-action="copy-link"]').should("be.visible");
		cy.window().then((win) => win.frappe.set_route("Form", "Document", standalone));
		cy.location("pathname").should("eq", form(standalone));
		cy.get(".dms-form-card").should("not.exist");
		cy.contains(".page-head:visible .custom-actions button", "Upload New Version").should("be.visible");
		const title = "DMS-LOCAL-DEMO standalone " + standalone;
		cy.get('.form-page:visible [data-fieldname="title"] input:visible').clear().type(title);
		cy.get(".page-actions:visible .primary-action").contains("Save").click();
		cy.window().should((win) => expect(win.cur_frm.is_dirty()).not.to.be.ok);
		cy.reload();
		cy.get('.form-page:visible [data-fieldname="title"] input:visible').should("have.value", title);
	});

	it("keeps the same controls available on a narrow dark Desk form", () => {
		const {document, v1} = data();
		cy.viewport(390, 844);
		loginDeskSession(reader);
		visitDesk(form(document, v1));
		cy.get(picker).should("have.value", v1);
		cy.window().then((win) => win.frappe.ui.set_theme("dark"));
		cy.get("html").should("have.attr","data-theme","dark");
		cy.get(commands + ' [data-action="copy-link"]').should("be.visible");
		cy.get(commands + ' [data-action="download"]').should("be.visible");
		cy.document().should((doc) => expect(doc.documentElement.scrollWidth).to.be.at.most(doc.documentElement.clientWidth + 1));
	});
});
