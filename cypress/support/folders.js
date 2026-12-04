import { expandDesktopSearch, loginDeskSession, visitDesk } from "./desk";

export const base = "/app/document-management-console";
export const listing = "/api/method/dinext_dms.console.list_documents";
export const toggle = "[data-dms-folder-toggle]";
export const trail = ".dms-folder-trail";
export const editor = Cypress.env("dmsActor") || "dms-editor@example.test";
export const data = () => Cypress.env("dmsFolders");
export const modal = ".modal.show:visible";
export const menu = ".dms-folder-menu";
export const row = label => cy.contains(".paperless-card, .paperless-large-card, .paperless-list tbody tr", label);
export const action = key => cy.get(menu).find('[data-folder-action="' + key + '"]');
export const home = () => checkRoot(() => cy.get(trail).find("[data-folder-home]").click());

function assertNoDeskMessage() {
	return cy.get("body").should($body => {
		const message = $body.find(".modal.show:visible .msgprint:visible").last();
		if (!message.length) return;
		const content = message.clone();
		content.find("pre, code, script, textarea").remove();
		const reason = content.text().split(/Traceback|Request Headers|Cookie:|Authorization:/i)[0]
			.replace(/\b(?:sid|password|api_secret|access_token|refresh_token)\s*[:=]\s*[^\s,;]+/gi, "[redacted]")
			.replace(/\b[\da-f]{20,}\b/gi, "[redacted]").replace(/\bHome\/[^,;\n]+/g, "Home/[folder]")
			.replace(/[\w.+%-]+@[\w.-]+\.[a-z]{2,}/gi, "[user]").replace(/\s+/g, " ").trim().slice(0, 240);
		throw new Error("Desk displayed a message after opening the folder list: " + reason);
	});
}

function checkRoot(trigger) {
	const f = data();
	const root = Cypress._.uniqueId("folderRoot");
	const searched = root + "Search";
	const wait = alias => cy.wait("@" + alias, { responseTimeout: 120000, log: false });
	const fixtureRow = items => items.find(item => item.is_folder && item.folder_id === f.parent);
	function result(response) {
		expect(response?.statusCode, "folder root HTTP status").to.equal(200);
		const page = response.body?.message;
		expect(Array.isArray(page?.items), "folder root response contains items").to.equal(true);
		return page;
	}
	function checkTitle(match, count) {
		expect(Boolean(match), "synthetic folder in response containing " + count + " items").to.equal(true);
		expect(match.title === f.parent_label, "synthetic folder title in HTTP response").to.equal(true);
	}
	cy.intercept({ method: "GET", pathname: listing }, request => {
		const filters = JSON.parse(request.query.filters);
		if (!filters.folder_mode || filters.folder || Number(request.query.start) !== 0) return;
		if (filters.query !== "" && filters.query !== f.parent_label) return;
		request.alias = filters.query ? searched : root;
		request.continue();
	});
	trigger();
	cy.get(trail).should("be.visible");
	wait(root).then(({ response }) => {
		const page = result(response);
		const match = fixtureRow(page.items);
		if (match || !page.next) {
			checkTitle(match, page.items.length);
			return;
		}
		// The fixture can be past the first page on a populated site.
		cy.get(".paperless-toolbar .search-box input").type(f.parent_label);
		return wait(searched).then(({ response: searchResponse }) => {
			const found = result(searchResponse);
			checkTitle(fixtureRow(found.items), found.items.length);
		});
	});
	assertNoDeskMessage();
	return cy.get(".paperless-content", { log: false }).should($content => {
		const rows = $content.find(".paperless-card, .paperless-large-card, .paperless-list tbody tr");
		const buttons = $content.find("[data-dms-open-folder]");
		const nativeTitle = rows.toArray().some(el => el.textContent.includes(f.parent_label));
		const skeleton = Boolean($content.find(".skeleton-grid").length);
		const notice = Boolean($content.find("[role=status]:visible").length);
		const state = `rows=${rows.length}, folder buttons=${buttons.length}, native title=${nativeTitle}, skeleton=${skeleton}, notice=${notice}`;
		expect(buttons.toArray().some(el => el.textContent.trim() === f.parent_label),
			"synthetic folder rendered by the current layout after the root response (" + state + ")").to.equal(true);
	});
}

export function openRoot() {
	return checkRoot(() => {
		cy.get(toggle).should("have.attr", "aria-pressed", "false").click();
		cy.get(toggle).should("have.attr", "aria-pressed", "true");
	});
}

export function enter() {
	loginDeskSession(editor);
	visitDesk(base);
	return openRoot();
}

const folderTitle = label => cy.contains("[data-dms-open-folder]", new RegExp("^" + Cypress._.escapeRegExp(label) + "$"));
export const folderRow = label => folderTitle(label).closest(".paperless-card, .paperless-large-card, .paperless-list tbody tr");

export function focusFolderControl(label, selector = "[data-dms-open-folder]") {
	const toolbar = ".paperless-toolbar";
	const control = () => folderRow(label).find(selector);
	cy.get(toolbar).trigger("pointerleave", { pointerType: "mouse", scrollBehavior: false });
	control().then($control => {
		const button = $control[0];
		button.focus({ preventScroll: true });
		button.closest(".paperless-card, .paperless-large-card, tr")
			.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
	});
	return control().should($control => {
		const button = $control[0];
		const page = button.ownerDocument;
		const bar = page.querySelector(toolbar);
		if (button.closest(".paperless-content").scrollTop >= 24) {
			expect(bar.dataset.dmsSearchOpen, "compact search closed").to.equal("false");
		}
		expect(bar.hasAttribute("data-dms-search-animating"), "search toolbar settled").to.equal(false);
		expect(page.activeElement === button, "folder control focused").to.equal(true);
		const area = button.getBoundingClientRect();
		const hit = page.elementFromPoint(area.left + area.width / 2, area.top + area.height / 2);
		expect(button.contains(hit), "folder control unobstructed").to.equal(true);
	});
}

export function openFolder(label) {
	return focusFolderControl(label).click({ scrollBehavior: false });
}

export function openMenu(label) {
	focusFolderControl(label, "[data-dms-folder-menu]").click({ scrollBehavior: false });
	return cy.get(menu).should("be.visible").find(".dropdown-header strong").should("have.text", label);
}

export function checkFolderPage(id, label, navigate, verify = () => {}) {
	const alias = Cypress._.uniqueId("openedFolder");
	cy.intercept({ method: "GET", pathname: listing }, request => {
		const filters = JSON.parse(request.query.filters);
		if (filters.folder_mode && filters.folder === id && !filters.query && Number(request.query.start) === 0) {
			request.alias = alias;
			request.continue();
		}
	});
	navigate();
	cy.wait("@" + alias, { responseTimeout: 120000, log: false }).then(({ response }) => {
		expect(response?.statusCode, "selected folder HTTP status").to.equal(200);
		const page = response.body.message;
		const last = page.breadcrumbs?.at(-1);
		expect(last?.name === id && last?.label === label, "HTTP breadcrumb identifies the selected folder").to.equal(true);
		verify(page);
	});
	return cy.get(trail + ' [aria-current="page"]').should("have.text", label);
}

export function openParentForCreate(f, verify = () => {}) {
	checkFolderPage(f.parent, f.parent_label, () => openFolder(f.parent_label), page => {
		expect(Boolean(page.can_create_folder), "effective editor can create folders here").to.equal(true);
		verify(page);
	});
	return cy.get("[data-dms-new-folder]").should("exist");
}

export function checkField(name) {
	return cy.get(modal).last().find('[data-fieldname="' + name + '"] .input-area input[type=checkbox]')
		.should("have.length", 1).and("be.visible").and("be.enabled");
}

export function checkMenuHeader(name, privacy) {
	cy.get(menu + " .dropdown-header strong").should("have.text", name);
	cy.get(menu + " .dropdown-header small").should("have.text", privacy);
}

export function submit() {
	return cy.get(modal).last().find(".modal-footer .btn-primary").filter(":visible").click();
}

export function createFolder(title, privateFolder = false) {
	expandDesktopSearch();
	cy.get("[data-dms-new-folder]").should("be.visible").click({ scrollBehavior: false });
	cy.get(modal + ' [data-fieldname="is_dms"]').should("not.exist");
	if (privateFolder) checkField("is_private").check();
	cy.get(modal + ' [data-fieldname="title"] input').clear().type(title);
	submit();
	cy.get(modal).should("not.exist");
	return folderRow(title).should($row => {
		expect($row.find(".dms-folder-symbol:visible")).to.have.length(1);
		expect($row.find(".dms-folder-collage img")).to.have.length(0);
	});
}
