import { loginDeskSession, visitDesk } from "../support/desk";
import { data, editor, openNative } from "../support/document_form";

const page = "/app/document-management-console";
const panel = ".paperless-sidebar";
const opening = panel + " [data-dms-opening]";
const tabs = panel + " .dms-card-layout [role=tab]";
const rows = ".paperless-card, .paperless-list-card, .paperless-table tbody tr";
const openMethod = "/api/method/dinext_dms.console.open_document";

function otherDocument(...titles) {
	return cy.get(rows).filter((_, row) =>
		row.textContent.includes("DMS") && titles.every(title => !row.textContent.includes(title.trim()))
	).first();
}

function holdCard(alias) {
	let release;
	const gate = new Cypress.Promise(resolve => { release = resolve; });
	cy.intercept({ method: "GET", pathname: openMethod, times: 1 }, request =>
		request.continue(() => gate)
	).as(alias);
	return release;
}

function expectCompleteCard(alias) {
	cy.wait("@" + alias).then(({ response }) => {
		expect(response.statusCode).to.equal(200);
		expect(response.body.message.card_fields.fields).to.be.an("array");
	});
	cy.get(tabs).first().should("be.visible");
	cy.get(opening).should("not.exist");
}

describe("Opening and switching DMS cards", () => {
	it("opens immediately and keeps the list width while another card loads", () => {
		loginDeskSession(editor);
		visitDesk(page);
		cy.intercept("GET", "**/api/method/dinext_dms.console.get_revision_fields?*").as("fields");
		const releaseFirst = holdCard("firstCard");
		otherDocument().click();
		cy.get(opening).should("be.visible");
		cy.get(panel + " [data-action]").should("not.exist");
		cy.then(releaseFirst);
		expectCompleteCard("firstCard");

		cy.get(panel + " h4").invoke("text").then(title => {
			const list = ".paperless-main > .paperless-content";
			cy.get(list).then(($list) => {
				const width = $list[0].getBoundingClientRect().width;
				const releaseNext = holdCard("secondCard");
				otherDocument(title).click();
				cy.get(opening).should("be.visible");
				cy.get(list).should(($current) =>
					expect($current[0].getBoundingClientRect().width).to.be.closeTo(width, 1)
				);
				cy.then(releaseNext);
				expectCompleteCard("secondCard");
				cy.get(panel + " h4").should("not.have.text", title);
			});
		});
		cy.get("@fields.all").should("have.length", 0);
	});

	it("aborts the previous request when another document is selected", () => {
		const { document, v2 } = data();
		openNative(editor, document, v2);
		cy.window().then(win => cy.spy(win, "fetch").as("fetch"));
		cy.get(panel + " h4").invoke("text").then(title => {
			const releaseOld = holdCard("oldCard");
			otherDocument(title).click();
			cy.get(opening).should("be.visible");
			cy.get(panel + " h4").invoke("text").then(pending => {
				otherDocument(title, pending).click();
				cy.get(tabs).first().should("be.visible");
				cy.get("@fetch").should(spy => {
					const calls = spy.getCalls().filter(call => String(call.args[0]).includes(openMethod));
					expect(calls).to.have.length(2);
					expect(calls[0].args[1].signal.aborted).to.equal(true);
				});
				cy.then(releaseOld);
				cy.get(panel + " h4").should("not.have.text", pending);
			});
		});
	});

	it("closes a pending card when the search query changes", () => {
		const { document, v2, title } = data();
		openNative(editor, document, v2);
		cy.window().then(win => cy.spy(win, "fetch").as("fetch"));
		const release = holdCard("filteredCard");
		otherDocument(title).click();
		cy.get(opening).should("be.visible");
		cy.get(".paperless-toolbar .search-box input").focus().type("DMS-LOCAL-DEMO pending card filter");
		cy.get(panel).should("not.exist");
		cy.get("@fetch").should(spy => {
			const call = spy.getCalls().find(call => String(call.args[0]).includes(openMethod));
			expect(call.args[1].signal.aborted).to.equal(true);
		});
		cy.then(release);
		cy.get(panel).should("not.exist");
	});
});
