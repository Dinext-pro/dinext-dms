import { loginDeskSession, visitDesk } from "../support/desk";

const consoleUrl = "/app/document-management-console";
const readRevision = "/api/method/dinext_dms.api.read_revision";
const picker = "#dms-console-revision";
const preview = ".managed-sidebar .dms-original-preview";

function open(document, revision) {
	visitDesk(consoleUrl + "?" + new URLSearchParams({ document, revision }));
	cy.get(picker).should("have.value", revision);
}

function checkImage(revision) {
	cy.get(preview + " img").should(($image) => {
		const image = $image[0];
		const url = new URL(image.src);
		expect(url.pathname).to.equal(readRevision);
		expect(url.searchParams.get("revision")).to.equal(revision);
		expect(url.searchParams.get("representation")).to.equal("inline");
		expect(image.naturalWidth).to.equal(24);
	});
}

describe("Original file fallback in the DMS sidebar", () => {
	it("shows text and images for the selected revision and cancels a superseded text fetch", () => {
		const { editor, document, effective, working, text } = Cypress.env("dmsOriginalPreviews");
		cy.viewport(390, 844);
		loginDeskSession(editor);
		open(document, effective);
		cy.get(preview + " code").should("be.visible").and("have.text", text).find("strong").should("not.exist");
		cy.get(picker).select(working);
		checkImage(working);

		cy.intercept({ method: "GET", pathname: readRevision, query: { revision: effective, representation: "inline" } },
			(request) => request.continue((response) => response.setDelay(6000)));
		cy.window().then(win => cy.spy(win, "fetch").as("previewRequests"));
		cy.get(picker).select(effective);
		cy.get(preview).should("have.attr", "aria-busy", "true");
		let requestSignal;
		cy.get("@previewRequests").should(spy => {
			const call = spy.getCalls().find(({args}) => String(args[0]).includes(`revision=${effective}&representation=inline`));
			expect(call?.args[1].signal).to.exist;
			requestSignal = call.args[1].signal;
			expect(requestSignal.aborted).to.equal(false);
		});
		cy.get(picker).select(working);
		checkImage(working);
		cy.wrap(null).should(() => expect(requestSignal.aborted).to.equal(true));
		cy.get(preview + " code").should("not.exist");
	});

	it("uses a ready PDF and keeps the original download for an unsupported fallback", () => {
		const { editor, pdf, unsupported, empty } = Cypress.env("dmsOriginalPreviews");
		loginDeskSession(editor);
		open(pdf.document, pdf.revision);
		cy.get(".managed-sidebar .loan-pdf-toolbar").should("be.visible");
		cy.get(preview).should("not.exist");
		open(unsupported.document, unsupported.revision);
		cy.get(preview).should("contain.text", "Preview not available");
		cy.contains(".managed-sidebar .office-placeholder", "No file attached").should("not.be.visible");
		cy.get('.managed-sidebar a[aria-label="Download Original File"]').should("have.attr", "href")
			.and("contain", "representation=original");
		loginDeskSession("Administrator");
		visitDesk(consoleUrl + "?" + new URLSearchParams({ document: empty }));
		cy.contains(".managed-sidebar .dms-no-preview", "PDF preview is unavailable.").should("be.visible");
	});

	it("only supplies a preview for a revision the reader can access", () => {
		const { reader, document, effective, working, text } = Cypress.env("dmsOriginalPreviews");
		loginDeskSession(reader);
		open(document, effective);
		cy.get(preview + " code").should("have.text", text);
		cy.get(picker + " option").should("have.length", 1);
		cy.request({
			url: readRevision, qs: { revision: working, representation: "inline" }, failOnStatusCode: false,
		}).its("status").should("eq", 403);
	});
});
