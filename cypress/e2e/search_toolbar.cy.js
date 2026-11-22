import { login, visitDesk } from "../support/desk";

const fixture = Cypress.env("dmsSearchToolbar");
const consolePath = "/app/document-management-console";
const app = ".paperless-app";
const toolbar = ".paperless-toolbar";
const toggle = ".dms-search-toggle";
const searchInput = ".search-box input";
const search = toolbar + " " + searchInput;
const list = ".paperless-content";
const sidebar = ".managed-sidebar";
const categoryButton = ".categories-dropdown-btn";
const tagButton = ".tags-dropdown-btn";

function openDocument() {
	visitDesk(consolePath + "?" + new URLSearchParams({ document: fixture.document }));
	cy.get(sidebar).should("be.visible");
}

function checkExpanded(open) {
	cy.get(toggle).should("have.attr", "aria-expanded", String(open));
	cy.get(categoryButton).should(open ? "be.visible" : "not.be.visible");
}

function pressTab() {
	for (const type of ["rawKeyDown", "keyUp"]) {
		cy.then(() => Cypress.automation("remote:debugger:protocol", {
			command: "Input.dispatchKeyEvent",
			params: { type, key: "Tab", code: "Tab", windowsVirtualKeyCode: 9 },
		}));
	}
}

function hoverSearch() {
	cy.get(search).trigger("pointerover", { pointerType: "mouse" });
}

describe("Collapsible DMS search toolbar", () => {
	it("collapses at 24 px, overlays the list, and supports pinning and keyboard focus", () => {
		cy.viewport(1280, 880);
		login();
		visitDesk(consolePath);
		cy.contains(".paperless-card", fixture.title).should("exist");
		checkExpanded(true);
		cy.get(list).invoke("css", "max-height", "150px").scrollTo(0, 23);
		checkExpanded(true);
		cy.get(list).scrollTo(0, 24);
		cy.get(app).should("have.attr", "data-dms-search-layout", "compact");
		checkExpanded(false);

		cy.get(".paperless-main").then(($main) => {
			const top = $main[0].getBoundingClientRect().top;
			cy.get(list).then(($list) => {
				const scrollTop = $list[0].scrollTop;
				hoverSearch();
				checkExpanded(true);
				cy.wrap($main).should(($element) => {
					expect($element[0].getBoundingClientRect().top).to.equal(top);
				});
				cy.wrap($list).its("0.scrollTop").should("eq", scrollTop);
			});
		});
		cy.get(toolbar).trigger("pointerleave");
		checkExpanded(false);

		cy.get(search).focus();
		checkExpanded(true);
		cy.get(toggle).click().blur();
		cy.get(toolbar).trigger("pointerleave");
		checkExpanded(true);
		cy.get(categoryButton).click();
		cy.get(".categories-dropdown-menu").should("be.visible");
		cy.get(categoryButton).trigger("keydown", { key: "Escape" });
		checkExpanded(false);
		cy.focused().should("have.class", toggle.slice(1));
		cy.get(search).focus();
		checkExpanded(true);
		cy.get(".categories-dropdown-menu").should("not.exist");
		cy.get(search).blur();
		cy.get(toolbar).trigger("pointerleave");
		cy.get(toggle).focus();
		pressTab();
		cy.focused().should(($button) => expect($button.closest(".view-toggles")).to.have.length(1));
		checkExpanded(false);
		cy.get(list).scrollTo("top");
		checkExpanded(true);
	});

	it("overlays an open preview and keeps tags, categories and saved views usable in both themes", () => {
		cy.viewport(1280, 880);
		login();
		for (const theme of ["light", "dark"]) {
			openDocument();
			checkExpanded(false);
			cy.get(toolbar + " .doc-count").should("be.visible");
			cy.get(toolbar + " .view-toggles").should("be.visible");
			cy.window().then((win) => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			cy.get(sidebar).then(($panel) => {
				const top = $panel[0].getBoundingClientRect().top;
				cy.get(toggle).click();
				checkExpanded(true);
				cy.wrap($panel).should(($element) => {
					expect($element[0].getBoundingClientRect().top).to.equal(top);
				});
			});
			cy.get(toggle).blur();
			cy.get(toolbar).trigger("pointerleave");
			cy.get("body").trigger("keydown", { key: "Escape" });
			checkExpanded(false);
			cy.focused().should("have.class", toggle.slice(1));
			cy.get(toggle).click();
			cy.get(categoryButton).click();
			cy.contains(".categories-dropdown-menu label", fixture.category).find("input").check();
			cy.get(tagButton).click();
			cy.contains(".tags-dropdown-menu label", fixture.tag).find("input").check();
			cy.get(sidebar).should("be.visible");
			cy.get(toggle).click();
			checkExpanded(false);
			cy.get(toggle).click();
			cy.get(categoryButton).should("contain.text", "Categories: 1");
			cy.get(tagButton).should("contain.text", "Tags: 1");
			cy.get("[aria-label='Saved views']").select(fixture.savedView);
			cy.get(sidebar).should("not.exist");
			cy.get(search).should("have.value", fixture.title);
			cy.contains(".paperless-card", fixture.title).click();
			checkExpanded(false);
			cy.get(search).should("have.value", fixture.title);
		}
	});

	it("shows search and the toggle on mobile and returns to the results on input and clear", () => {
		for (const width of [390, 320]) {
			const russian = width === 320;
			login(russian ? Cypress.env("dmsSidebarHeader").russianUser : undefined);
			cy.viewport(width, 844);
			openDocument();
			checkExpanded(false);
			cy.get(toggle).should("have.attr", "aria-label", russian ? "Развернуть поиск" : "Expand search");
			cy.get(toolbar + " .doc-count").should("not.be.visible");
			cy.get(toolbar + " .view-toggles").should("not.be.visible");
			cy.get(search).focus();
			checkExpanded(false);
			cy.get(toolbar).should(($toolbar) => {
				const visible = [...$toolbar[0].children].filter((element) => element.getClientRects().length);
				expect(visible.map((element) => element.className)).to.deep.equal(["search-box", "dms-search-toggle-host"]);
				const [field, button] = [$toolbar.find(searchInput)[0], $toolbar.find(toggle)[0]]
					.map((element) => element.getBoundingClientRect());
				expect(field.top + field.height / 2).to.be.closeTo(button.top + button.height / 2, 1);
				expect($toolbar[0].ownerDocument.documentElement.scrollWidth).to.be.at.most(width);
			});
			cy.get(toggle).click();
			checkExpanded(true);
			cy.get(toggle).should("have.attr", "aria-label", russian ? "Свернуть поиск" : "Collapse search");
			cy.get(sidebar).should("be.visible");
			cy.get(toggle).click();
			checkExpanded(false);
			cy.get(search).type(fixture.title);
			cy.get(sidebar).should("not.exist");
			cy.location("search").should("eq", "");
			cy.focused().should("match", search);
			cy.contains(".paperless-card", fixture.title).click();
			checkExpanded(false);
			cy.get(search).clear();
			cy.get(sidebar).should("not.exist");
			cy.focused().should("match", search);
			cy.contains(".paperless-card", fixture.title).should("be.visible");
		}
	});
});
