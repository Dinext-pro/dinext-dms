import { loginDeskSession, visitDesk } from "../support/desk";
import { editor, reader, data, picker, commands, form } from "../support/document_form";

const path = "/app/document-management-console";
const card = ".paperless-sidebar";
const layout = card + " .dms-card-layout";

describe("Document navigation and metadata", () => {
	it("keeps the document-only console URL after opening a pasted Document link and reloading", () => {
		const {document, v1} = data();
		const query = "?" + new URLSearchParams({ document });
		loginDeskSession(reader);
		visitDesk(form(document));
		cy.location("pathname").should("eq", path);
		cy.get(picker).should("have.value", v1);
		cy.location("search").should("eq", query);
		cy.reload();
		cy.get(picker).should("have.value", v1);
		cy.location("search").should("eq", query);
	});

	it("replaces the form URL opened from the list and Back returns to the list", () => {
		const {document, v1, title} = data();
		loginDeskSession(reader);
		visitDesk("/app/document");
		cy.window().should(win => expect(win.cur_list?.method).to.equal("dinext_dms.document_desk.get_list"));
		cy.window().then(win => win.cur_list.filter_area.add([["Document", "name", "=", document]]));
		cy.get('.list-row-container a[href$="/' + document + '"]').first().click();
		cy.location("pathname").should("eq", path);
		cy.get(picker).should("have.value", v1).find("option").should("have.length", 1);
		cy.location("search").should("eq", "?" + new URLSearchParams({ document }));
		cy.get(card + " h4").should("contain.text", title);
		cy.get(card + " canvas", {timeout: 60000}).should("be.visible");
		cy.go("back");
		cy.location("pathname").should("eq", "/app/document");
	});

	it("preserves the selected revision and PDF page and denies an inaccessible draft", () => {
		const {document, v1, v2, draftTitle} = data();
		loginDeskSession(editor);
		visitDesk(form(document, v2) + "&page=1");
		cy.location("search").should("include", "page=1");
		cy.get(card + " h4").should("contain.text", draftTitle);
		cy.reload();
		cy.get(picker).should("have.value", v2);
		cy.location("search").should("include", "revision=" + v2).and("include", "page=1");
		cy.get(picker).select(v1);
		cy.location("search").should("include", "revision=" + v1);
		cy.get(commands + ' [data-action="download"]').should("have.attr", "href").and("include", v1);
		loginDeskSession(reader);
		visitDesk(form(document, v2));
		cy.contains("Document is unavailable.").should("be.visible");
		cy.get(card).should("not.exist");
	});

	it("edits a standalone Document through its native provider", () => {
		const {standalone} = data();
		loginDeskSession("Administrator");
		visitDesk(form(standalone));
		cy.location("pathname").should("eq", path);
		cy.contains(commands + " button", "Upload New Version").should("be.visible");
		const title = "DMS-LOCAL-DEMO standalone " + Date.now();
		cy.get(commands + ' [data-action="edit"]').click();
		cy.get('.dms-card-layout [data-fieldname="title"] input:visible').clear().type(title);
		cy.get(commands + ' [data-action="save-edit"]').click();
		cy.get(card + " h4").should("have.text", title);
		cy.reload();
		cy.get(card + " h4").should("have.text", title);
	});

	for (const [theme, width] of [["light", 1420], ["dark", 390]]) {
		it("renders Document tabs on " + theme + " Desk", () => {
			const {document, v1} = data();
			cy.viewport(width, 900);
			loginDeskSession(reader);
			visitDesk(form(document, v1));
			cy.window().then(win => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			cy.get(layout + " button[role=tab]").first().should("contain.text", "Preview").and("have.class", "active");
			cy.get(card + " canvas", {timeout: 60000}).should("be.visible");
			cy.get(layout + ' button[data-fieldname="tab_notes"]').click().should("have.class", "active");
			cy.get(layout + ' [data-fieldname="description"]').should("be.visible");
			cy.get(layout + ' button[data-fieldname="tab_ocr"]').click();
			cy.get(layout + ' [data-fieldname="ocr_content"]').should("be.visible");
			cy.get(layout + ' button[data-fieldname="dms_preview"]').click();
			cy.get(card + " canvas").should("be.visible");
			cy.document().should(doc => expect(doc.documentElement.scrollWidth).to.be.at.most(doc.documentElement.clientWidth + 1));
		});
	}
});
