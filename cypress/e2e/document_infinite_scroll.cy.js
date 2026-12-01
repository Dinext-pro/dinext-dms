import { loginDeskSession, visitDesk } from "../support/desk";
import { data, editor, openNative, picker } from "../support/document_form";

const route = "/app/document-management-console";
const method = "/api/method/dinext_dms.console.list_documents";
const viewport = ".paperless-content";
const cards = ".paperless-grid .paperless-card";
const more = "button[data-dms-load-more]";
const search = ".paperless-toolbar .search-box input";

function rows(first, count) {
	return Array.from({ length: count }, (_, index) => {
		const number = String(first + index).padStart(4, "0");
		return {
			name: "scroll" + number, document: "DOC-2099-" + number,
			title: "DMS scrolling " + number, number: 1, state: "Registered",
		};
	});
}

function reply(request, items, next, nextCursor = null) {
	request.reply({ body: { message: { items, next, next_cursor: nextCursor } } });
}

describe("Infinite scrolling in the DMS console", () => {
	it("fetches before the bottom and keeps the selected card and loaded rows", () => {
		const { document, v2 } = data();
		let release;
		const pending = new Cypress.Promise(resolve => { release = resolve; });
		cy.intercept({ method: "GET", pathname: method }, request => {
			const offset = Number(request.query.start);
			expect(offset).to.be.oneOf([0, 31]);
			if (offset === 31) {
				expect(request.query.cursor).to.equal("synthetic-next-page");
				request.alias = "nextBatch";
				return pending.then(() => reply(request, rows(25, 2), null));
			} else {
				reply(request, rows(1, 25), 31, "synthetic-next-page");
			}
		});
		openNative(editor, document, v2);
		cy.get(cards).should("have.length", 25);
		cy.get(viewport).then(($list) => {
			const { scrollHeight, clientHeight } = $list[0];
			expect(scrollHeight - clientHeight, "scrollable list").to.be.gt(600);
			cy.wrap($list).scrollTo(0, scrollHeight - clientHeight - 400);
		});
		cy.get(more, { timeout: 3000 }).should("have.attr", "aria-busy", "true");
		cy.get(viewport).should(($list) => {
			const { scrollHeight, clientHeight, scrollTop } = $list[0];
			expect(scrollHeight - clientHeight - scrollTop, "distance to the bottom").to.be.gt(300);
		});
		cy.get(cards).should("have.length", 25);
		cy.get(viewport).scrollTo("bottom");
		cy.then(release);
		cy.wait("@nextBatch", { requestTimeout: 3000 }).its("response.statusCode").should("eq", 200);
		cy.get("@nextBatch.all").should("have.length", 1);

		cy.get(cards).should("have.length", 26).first().should("contain.text", "DMS scrolling 0001");
		cy.get(cards).last().should("contain.text", "DMS scrolling 0026");
		cy.get(viewport).invoke("scrollTop").should("be.gt", 0);
		cy.get(picker).should("have.value", v2);
		cy.get(more).should("not.be.visible");

		cy.get(search).focus();
		cy.get('.view-toggles [title="Table View"]').click();
		cy.get(".paperless-list tbody tr").should("have.length", 26);
		cy.get(search).focus();
		cy.get('.view-toggles [title="List Cards"]').click();
		cy.get(".paperless-large-card").should("have.length", 26);
		cy.get(picker).should("have.value", v2);
	});

	it("discards an old append when the search changes", () => {
		let release;
		const pending = new Cypress.Promise(resolve => { release = resolve; });
		cy.intercept({ method: "GET", pathname: method }, request => {
			const { query } = JSON.parse(request.query.filters);
			const offset = Number(request.query.start);
			if (query) {
				expect(offset).to.equal(0);
				request.alias = "filteredBatch";
				reply(request, rows(90, 1), null);
			} else if (offset) {
				request.alias = "oldBatch";
				return pending.then(() => reply(request, rows(26, 2), null));
			} else {
				reply(request, rows(1, 25), 25);
			}
		});
		loginDeskSession(editor);
		visitDesk(route);
		cy.get(cards).should("have.length", 25);
		cy.get(more).click();
		cy.get(more).should("have.attr", "aria-disabled", "true");
		cy.get(search).focus().type("replacement results");
		cy.wait("@filteredBatch");
		cy.get(cards).should("have.length", 1).and("contain.text", "DMS scrolling 0090");
		cy.then(release);
		cy.wait("@oldBatch");
		cy.get(cards).should("have.length", 1).and("contain.text", "DMS scrolling 0090");
		cy.get(viewport).invoke("scrollTop").should("eq", 0);
	});

	it("retains existing results after a failed append and retries the same offset", () => {
		let attempts = 0;
		cy.intercept({ method: "GET", pathname: method }, request => {
			const offset = Number(request.query.start);
			if (!offset) {
				reply(request, rows(1, 25), 29);
				return;
			}
			expect(offset).to.equal(29);
			request.alias = "nextBatch";
			if (++attempts === 1) {
				request.reply({ statusCode: 500, body: {} });
			} else {
				reply(request, rows(26, 1), null);
			}
		});
		loginDeskSession(editor);
		visitDesk(route);
		cy.get(cards).should("have.length", 25);
		cy.get(viewport).scrollTo("bottom");
		cy.wait("@nextBatch").its("response.statusCode").should("eq", 500);
		cy.get(".paperless-pagination [role=status]").should("contain.text", "Failed to load documents");
		cy.get(cards).should("have.length", 25);
		cy.get("@nextBatch.all").should("have.length", 1);
		cy.get(more).focus().should("have.focus").click();
		cy.wait("@nextBatch").its("response.statusCode").should("eq", 200);
		cy.get(cards).should("have.length", 26);
		cy.get(more).should("not.be.visible");
	});
});
