import { loginDeskSession, visitDesk } from "../support/desk";
import { picker } from "../support/document_form";

const list = "/app/dinext-document-revision";
const consolePath = "/app/document-management-console";
const form = revision => list + "/" + encodeURIComponent(revision);

function checkRevision(document, revision) {
	cy.location("pathname").should("eq", consolePath);
	cy.get(picker).should("have.value", revision);
	cy.location("search").should(search => {
		const params = new URLSearchParams(search);
		expect(params.get("document")).to.equal(document);
		expect(params.get("revision")).to.equal(revision);
	});
}

function trashAction(action, document) {
	return cy.window().then(win => win.frappe.call({
		method: "dinext_dms.trash." + action, type: "POST", args: { document },
	}));
}

function checkUnavailable() {
	cy.location("pathname").should("eq", consolePath);
	cy.contains("Document is unavailable.").should("be.visible");
	cy.get(picker).should("not.exist");
}

describe("Desk revision links in the DMS console", () => {
	let trashed;

	afterEach(() => {
		if (trashed) trashAction("restore", trashed).then(() => { trashed = null; });
	});

	it("opens the linked historical, effective and draft revisions", () => {
		const previous = Cypress.env("dmsConfiguredAcknowledgment");
		const { author, document, effective, working } = Cypress.env("dmsRevisionAuthor");
		loginDeskSession("Administrator");
		visitDesk(form(previous.revision));
		checkRevision(previous.document, previous.revision);
		loginDeskSession(author);
		visitDesk(form(effective));
		checkRevision(document, effective);
		cy.window().then(win => {
			// The redirect unloads Desk before set_route's deferred completion callback can run.
			win.frappe.set_route("Form", "Dinext Document Revision", working);
		});
		checkRevision(document, working);
	});

	it("does not substitute the published revision for an inaccessible draft", () => {
		const { reader, document, effective, working } = Cypress.env("dmsRevisionAuthor");
		loginDeskSession(reader);
		visitDesk(form(effective));
		checkRevision(document, effective);
		visitDesk(form(working));
		checkUnavailable();
	});

	it("returns to the list on Back and reopens the same revision on Forward", () => {
		const { document, working } = Cypress.env("dmsRevisionAuthor");
		loginDeskSession("Administrator");
		visitDesk(list + "?name=" + encodeURIComponent(working));
		cy.get('.list-row-container a[href="' + form(working) + '"]').first().click();
		checkRevision(document, working);
		cy.go("back");
		cy.location("pathname").should("eq", list);
		cy.go("forward");
		checkRevision(document, working);
	});

	it("reports a trashed document as unavailable until it is restored", () => {
		const { author, document, working } = Cypress.env("dmsRevisionAuthor");
		loginDeskSession(author);
		visitDesk(form(working));
		checkRevision(document, working);
		trashAction("move_to_trash", document).then(() => { trashed = document; });
		visitDesk(form(working));
		checkUnavailable();
		trashAction("restore", document).then(() => { trashed = null; });
		visitDesk(form(working));
		checkRevision(document, working);
	});

	it("opens the catalog for a temporary revision form", () => {
		loginDeskSession(Cypress.env("dmsRevisionAuthor").author);
		visitDesk(form("new-dinext-document-revision-1"));
		cy.location("pathname").should("eq", consolePath);
		cy.get(".paperless-toolbar").should("be.visible");
		cy.get(picker).should("not.exist");
	});
});
