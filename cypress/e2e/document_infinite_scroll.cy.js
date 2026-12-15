import { loginDeskSession, visitDesk } from "../support/desk";
import { editor, openNative, picker } from "../support/document_form";

const route = "/app/document-management-console";
const method = "/api/method/dinext_dms.console.list_documents";
const semanticMethod = "/api/method/dinext_dms.console.semantic_documents";
const trashMethod = "/api/method/dinext_dms.trash.list_trashed";
const semanticButton = '[data-dms-tool="semantic"]';
const categoryButton = ".categories-dropdown-btn";
const category = "DMS scrolling category";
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

function reply(request, items, next, nextCursor = null, metadata = {}) {
	request.reply({ body: { message: { items, next, next_cursor: nextCursor, ...metadata } } });
}

function controlFooter() {
	let notify;
	cy.on("window:before:load", (win) => {
		const NativeObserver = win.IntersectionObserver;
		win.IntersectionObserver = class extends NativeObserver {
			constructor(callback, options) {
				super(callback, options);
				this.callback = callback;
			}
			observe(target) {
				if (!target.matches(".paperless-pagination")) return super.observe(target);
				notify = (...states) => this.callback(states.map(isIntersecting => ({ target, isIntersecting })));
			}
		};
	});
	return () => cy.wrap(null).should(() => expect(notify).to.be.a("function")).then(() => {
		notify(false, true);
		notify(false, true);
	});
}

function allowListModes() {
	cy.intercept("GET", "**/api/method/dinext_dms.console.options*", request => {
		request.alias = "scrollOptions";
		request.continue(response => {
			const options = response.body.message;
			options.semantic_available = true;
			options.can_create = true;
			options.categories.push({ name: category });
		});
	});
}

describe("Infinite scrolling in the DMS console", () => {
	it("loads once when the last queued footer observation is visible", () => {
		const notifyFooter = controlFooter();
		cy.intercept({ method: "GET", pathname: method }, (request) => {
			const start = Number(request.query.start);
			request.alias = start ? "fastBatch" : "firstBatch";
			if (start) expect(request.query.cursor).to.equal("fast-next-page");
			reply(request, start ? rows(26, 1) : rows(1, 25), start ? null : 25, start ? null : "fast-next-page");
		});
		loginDeskSession(editor);
		visitDesk(route);
		cy.wait("@firstBatch");
		cy.get(cards).should("have.length", 25);
		notifyFooter();
		cy.wait("@fastBatch", { requestTimeout: 3000 });
		cy.get(cards).should("have.length", 26);
		cy.get(more).should("not.be.visible");
		cy.get("@fastBatch.all").should("have.length", 1);
	});

	for (const size of [25, 10]) {
		it("loads each list using a server batch size of " + size, () => {
			controlFooter();
			allowListModes();
			const total = size * 2 + 3;
			const stub = (pathname, mode) => {
				cy.intercept({ method: "GET", pathname }, request => {
					const initial = JSON.parse(request.query.filters);
					const kind = mode || (initial.folder_mode ? "folders" :
						initial.query ? "text" : initial.categories.length ? "filtered" : "catalog");
					const start = Number(request.query.start);
					const next = start + size < total ? start + size : null;
					if (kind !== "trash" && start) expect(request.query.cursor).to.equal(kind + start);
					request.alias = kind + (start ? "Next" : "First");
					reply(request, rows(start + 1, Math.min(size, total - start)), next,
						next && kind !== "trash" ? kind + next : null, { page_size: size });
				});
			};
			stub(method);
			stub(semanticMethod, "semantic");
			stub(trashMethod, "trash");
			const assertList = (mode) => {
				cy.wait("@" + mode + "First");
				cy.get(cards).should("have.length", size);
				for (const count of [2 * size, total]) {
					cy.get(more).click();
					cy.wait("@" + mode + "Next");
					cy.get(cards).should("have.length", count);
				}
				cy.get(cards).should($cards => {
					for (let index = 0; index < total; index++) {
						expect($cards[index].textContent).to.include(rows(index + 1, 1)[0].title);
					}
				});
				cy.get(more).should("not.be.visible");
			};
			loginDeskSession(editor);
			visitDesk(route);
			assertList("catalog");
			cy.get(search).focus();
			cy.get(categoryButton).click();
			cy.contains(".category-filter-item", category).find("input").check();
			cy.get(search).click();
			assertList("filtered");
			cy.get(search).type("synthetic scrolling text");
			assertList("text");
			cy.get(search).focus();
			cy.get(semanticButton).click();
			assertList("semantic");
			cy.get(search).focus().clear();
			cy.wait("@filteredFirst");
			cy.get("[data-dms-folder-toggle]").click();
			assertList("folders");
			cy.get(search).focus();
			cy.get('.paperless-toolbar button[aria-label="Document Tools"]').click();
			cy.get('[data-dms-tool="trash"]').click();
			assertList("trash");
		});
	}

	it("restarts a list with the new batch size", () => {
		controlFooter();
		let size = 25;
		cy.intercept({ method: "GET", pathname: method }, request => {
			const start = Number(request.query.start);
			request.alias = start ? "changedBatch" : "firstBatch";
			reply(request, rows(start + 1, size), start + size, null, { page_size: size });
		});
		loginDeskSession(editor);
		visitDesk(route);
		cy.wait("@firstBatch");
		cy.get(cards).should("have.length", 25);
		cy.then(() => { size = 10; });
		cy.get(more).click();
		cy.wait("@changedBatch");
		cy.wait("@firstBatch");
		cy.get(cards).should("have.length", 10).first().should("contain.text", "DMS scrolling 0001");
		cy.get(viewport).invoke("scrollTop").should("eq", 0);
	});

	it("replaces the semantic list when its continuation expires", () => {
		controlFooter();
		allowListModes();
		let replacements = 0;
		cy.intercept({ method: "GET", pathname: method }, request => reply(request, rows(1, 25), null));
		cy.intercept({ method: "GET", pathname: semanticMethod }, request => {
			const start = Number(request.query.start);
			request.alias = start ? "semanticAppend" : "semanticFirst";
			if (!start) return reply(request, rows(1, 10), 10, "initial-cursor", { page_size: 10 });
			if (request.query.cursor === "initial-cursor") {
				replacements++;
				return reply(request, rows(20, 10), 10, "fresh-cursor", { page_size: 10, reset_paging: true });
			}
			expect(request.query.cursor).to.equal("fresh-cursor");
			reply(request, rows(30, 1), null, null, { page_size: 10 });
		});
		loginDeskSession(editor);
		visitDesk(route + "?query=expiring%20synthetic%20search");
		cy.wait("@scrollOptions");
		cy.get(cards).should("have.length", 25);
		cy.get(search).focus();
		cy.get(semanticButton).should("be.enabled").click();
		cy.wait("@semanticFirst");
		cy.get(cards).should("have.length", 10);
		cy.get(more).click();
		cy.wait("@semanticAppend");
		cy.get(cards).should("have.length", 10);
		cy.get(cards).first().should("contain.text", "DMS scrolling 0020");
		cy.get(more).click();
		cy.wait("@semanticAppend");
		cy.get(cards).should("have.length", 11);
		cy.get(cards).last().should("contain.text", "DMS scrolling 0030");
		cy.get(more).should("not.be.visible");
		cy.then(() => expect(replacements).to.equal(1));
	});

	it("fetches before the bottom and keeps the selected card and loaded rows", () => {
		const { document } = Cypress.env("dmsSearchToolbar");
		const { working } = Cypress.env("dmsSidebarHeader");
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
		openNative(editor, document, working);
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
		cy.get(picker).should("have.value", working);
		cy.get(more).should("not.be.visible");

		cy.get(search).focus();
		cy.get('.view-toggles [title="Table View"]').click();
		cy.get(".paperless-list tbody tr").should("have.length", 26);
		cy.get(search).focus();
		cy.get('.view-toggles [title="List Cards"]').click();
		cy.get(".paperless-large-card").should("have.length", 26);
		cy.get(picker).should("have.value", working);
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
