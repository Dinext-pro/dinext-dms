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

function openDocument(query = "") {
	const params = new URLSearchParams({ document: fixture.document });
	if (query) params.set("query", query);
	visitDesk(consolePath + "?" + params);
	cy.get(sidebar).should("be.visible");
}

function checkSidebarClosed() {
	cy.get(sidebar).should("not.exist");
	cy.location("search").should("eq", "");
}

function checkExpanded(open) {
	cy.get(toolbar).should("have.attr", "data-dms-search-open", String(open));
	cy.get(toolbar).should("not.have.attr", "data-dms-search-animating");
}

function firstRow(element, expanded) {
	const searchBox = element.querySelector(".search-box").getBoundingClientRect();
	return [...element.children].filter((child) => {
		const box = child.getBoundingClientRect();
		return box.height > 0 && (expanded ? box.top < searchBox.bottom && box.bottom > searchBox.top : !child.inert);
	}).map((child) => [child.className, child.textContent.trim(), Math.round(child.getBoundingClientRect().left)]);
}

function hoverSearch() {
	cy.get(search).trigger("pointerover", { pointerType: "mouse" });
}

describe("Collapsible DMS search toolbar", () => {

	it("keeps the expanded Desk sidebar above the search toolbar", () => {
		const rail = ".dinext-ws-rail-section";
		const flyout = rail + " .list-sidebar.overlay-sidebar";
		cy.viewport(1440, 880);
		login();
		cy.visit(consolePath, {
			onBeforeLoad(win) {
				win.localStorage.setItem("dinext_workspace_sidebar_collapsed", "1");
			},
		});
		checkExpanded(true);
		cy.get("body").should("have.class", "dinext-ws-sidebar-collapsed");
		cy.get(rail).filter(":visible").then(($rail) => {
			const win = $rail[0].ownerDocument.defaultView;
			win.$($rail[0]).trigger("mouseenter");
		});
		cy.get("body").should("have.class", "dinext-ws-sidebar-hover-open");
		cy.get(flyout).filter(":visible").should(($flyout) => {
			const element = $flyout[0];
			const page = element.ownerDocument;
			const nav = element.getBoundingClientRect();
			const bar = page.querySelector(toolbar).getBoundingClientRect();
			const x = Math.max(nav.left, bar.left) + 20;
			const y = Math.max(nav.top, bar.top) + 20;
			expect(nav.right, "overlapping navigation width").to.be.greaterThan(x);
			expect(nav.bottom, "overlapping navigation height").to.be.greaterThan(y);
			expect(element.contains(page.elementFromPoint(x, y)), "Desk captures the pointer over the toolbar").to.be.true;
		});
	});

	it("collapses after switching out of Grid View and back with the mouse", () => {
		const view = (icon) => toolbar + " .view-toggles button:has(> .fa-" + icon + ")";
		cy.viewport(1120, 880);
		login();
		visitDesk(consolePath);
		cy.contains(".paperless-card", fixture.title).should("exist");
		checkExpanded(true);
		cy.get(list).invoke("css", "max-height", "150px");
		for (const [icon, container] of [["th-list", ".paperless-large-cards"], ["list", "table"]]) {
			cy.get(view(icon)).click().should("have.class", "active");
			cy.get(list + " " + container).should("exist");
			cy.get(view("th")).click().should("have.class", "active");
			cy.get(toolbar).trigger("pointerleave");
			cy.get(list).scrollTo(0, 24);
			cy.get(app).should("have.attr", "data-dms-search-layout", "compact");
			checkExpanded(false);
			hoverSearch();
			checkExpanded(true);
			cy.get(toolbar).trigger("pointerleave");
			cy.get(list).scrollTo("top");
			checkExpanded(true);
		}
		cy.get(list).scrollTo(0, 24);
		checkExpanded(false);
		cy.get(search).focus();
		checkExpanded(true);
	});

	it("keeps Table View aligned below the toolbar with and without a preview", () => {
		const table = ".paperless-list > table";
		cy.viewport(1280, 880);
		login();
		visitDesk(consolePath);
		cy.contains(".paperless-card", fixture.title).should("exist");
		checkExpanded(true);
		cy.get(".paperless-grid").then(($grid) => {
			const page = $grid[0].ownerDocument;
			const toolbarBottom = () => page.querySelector(toolbar).getBoundingClientRect().bottom;
			const gridTop = $grid[0].getBoundingClientRect().top;
			const gap = gridTop - toolbarBottom();
			const listInset = gridTop - page.querySelector(list).getBoundingClientRect().top;
			cy.get(".view-toggles button:has(> .fa-list)").click();
			cy.get(table).should(($table) => {
				const top = $table[0].getBoundingClientRect().top;
				expect(top - toolbarBottom(), "spacing below the toolbar").to.be.closeTo(gap, 0.5);
			});
			cy.get(table + " tbody tr").first().click();
			cy.get(list).scrollTo("top");
			checkExpanded(false);
			cy.get(sidebar).should("be.visible");
			cy.get(table).should(($table) => {
				const top = $table[0].getBoundingClientRect().top;
				const previewTop = page.querySelector(sidebar).getBoundingClientRect().top;
				expect(top - previewTop, "table aligned with the preview").to.be.closeTo(listInset, 0.5);
			});
		});
	});

	it("folds to the existing first row at 24 px and opens with a delayed animation", () => {
		cy.viewport(1120, 880);
		login();
		visitDesk(consolePath);
		cy.contains(".paperless-card", fixture.title).should("exist");
		checkExpanded(true);
		cy.get(toggle).should("not.exist");
		cy.get(list).invoke("css", "max-height", "150px").scrollTo(0, 23);
		checkExpanded(true);
		cy.get(toolbar).then(($toolbar) => {
			const element = $toolbar[0];
			const original = firstRow(element, true);
			cy.get(list).scrollTo(0, 24);
			cy.get(app).should("have.attr", "data-dms-search-layout", "compact");
			checkExpanded(false);
			cy.wrap($toolbar).should(() => {
				expect(firstRow(element, false)).to.deep.equal(original);
			});

			cy.get(".paperless-main").then(($main) => {
				const win = element.ownerDocument.defaultView;
				const top = $main[0].getBoundingClientRect().top;
				const collapsedHeight = element.getBoundingClientRect().height;
				const animation = new Cypress.Promise((resolve) => {
					let hoveredAt;
					element.addEventListener("pointerover", () => {
						hoveredAt = win.performance.now();
					}, { once: true });
					function onHeightTransition(event) {
						if (event.target !== element || event.propertyName !== "height") return;
						element.removeEventListener("transitionstart", onHeightTransition);
						resolve(win.performance.now() - hoveredAt);
					}
					element.addEventListener("transitionstart", onHeightTransition);
				});
				hoverSearch();
				cy.then(() => animation).should("be.at.least", 100);
				checkExpanded(true);
				cy.wrap($toolbar).should(() => expect(element.getBoundingClientRect().height).to.be.greaterThan(collapsedHeight));
				cy.wrap($main).should(() => expect($main[0].getBoundingClientRect().top).to.be.closeTo(top, 0.5));
				cy.get(list).its("0.scrollTop").should("eq", 24);
			});
		});
		cy.get(toolbar).trigger("pointerleave");
		checkExpanded(false);

		cy.get(search).focus();
		checkExpanded(true);
		cy.get(categoryButton).click();
		cy.get(".categories-dropdown-menu").should("be.visible");
		cy.get(categoryButton).trigger("keydown", { key: "Escape" });
		checkExpanded(false);
		cy.focused().should("match", search);
		cy.get(".categories-dropdown-menu").should("not.exist");
		cy.get(search).blur();
		cy.get(list).scrollTo("top");
		checkExpanded(true);

		cy.viewport(1600, 1000);
		cy.get(toolbar).then(($toolbar) => {
			const element = $toolbar[0];
			const original = firstRow(element, true);
			cy.get(list).scrollTo(0, 24);
			checkExpanded(false);
			cy.wrap($toolbar).should(() => expect(firstRow(element, false)).to.deep.equal(original));
		});
	});

	it("overlays the preview and closes it when categories, tags or saved views change", () => {
		cy.viewport(1280, 880);
		login();
		for (const theme of ["light", "dark"]) {
			openDocument(fixture.title);
			checkExpanded(false);
			cy.get(toggle).should("not.exist");
			cy.window().then((win) => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			cy.get(sidebar).then(($panel) => {
				const top = $panel[0].getBoundingClientRect().top;
				hoverSearch();
				checkExpanded(true);
				cy.wrap($panel).should(($element) => {
					expect($element[0].getBoundingClientRect().top).to.be.closeTo(top, 0.5);
				});
			});

			const reopen = () => {
				cy.contains(".paperless-card .doc-title", fixture.title).click();
				cy.get(sidebar).should("be.visible");
				cy.get(search).focus();
				checkExpanded(true);
			};
			cy.get(categoryButton).click();
			cy.get(sidebar).should("be.visible");
			cy.contains(".categories-dropdown-menu label", fixture.category).find("input").check();
			checkSidebarClosed();
			reopen();
			cy.get(tagButton).click();
			cy.contains(".tags-dropdown-menu label", fixture.tag).find("input").check();
			checkSidebarClosed();
			cy.get(categoryButton).should("contain.text", "Categories: 1");
			cy.get(tagButton).should("contain.text", "Tags: 1");
			reopen();
			cy.get("[aria-label='Saved views']").select(fixture.savedView);
			checkSidebarClosed();
			cy.get(search).should("have.value", fixture.title);
			cy.contains(".paperless-card", fixture.title).click();
			checkExpanded(false);
			cy.get(search).should("have.value", fixture.title);
		}
	});

	it("closes on company, revision scope and text changes while a refresh keeps the selection", () => {
		cy.viewport(1440, 900);
		login();
		openDocument(fixture.title);
		cy.get(search).focus();
		checkExpanded(true);
		cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*").as("filteredDocuments");
		cy.get(toolbar + " > .btn-refresh").filter(":has(.fa-refresh)").click();
		cy.wait("@filteredDocuments").its("response.statusCode").should("eq", 200);
		cy.get(sidebar).should("be.visible");

		cy.get(toolbar + ' select[aria-label="Sort"]').select("title_asc");
		cy.wait("@filteredDocuments").its("response.statusCode").should("eq", 200);
		cy.get(sidebar).should("be.visible");
		cy.get(toolbar + ' select[data-fieldname="company"]').select("DMS Acceptance Company");
		checkSidebarClosed();

		cy.contains(".paperless-card .doc-title", fixture.title).click();
		cy.get(search).focus();
		checkExpanded(true);
		cy.get(toolbar + ' select[data-fieldname="scope"]').select("archive");
		checkSidebarClosed();

		cy.contains(".paperless-card .doc-title", fixture.title).click();
		cy.get(sidebar).should("be.visible");
		cy.get(search).clear();
		checkSidebarClosed();
		cy.focused().should("match", search);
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
				const visible = [...$toolbar[0].children].filter((element) => element.getClientRects().length && !element.inert);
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
			cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*", (request) => {
				if (JSON.parse(request.query.filters).query === fixture.title) request.alias = "mobileSearch";
			});
			cy.get(search).type(fixture.title);
			checkSidebarClosed();
			cy.focused().should("match", search);
			cy.wait("@mobileSearch").its("response.statusCode").should("eq", 200);
			cy.contains(".paperless-card", fixture.title).click();
			checkExpanded(false);
			cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*").as("mobileClear");
			cy.get(search).clear();
			checkSidebarClosed();
			cy.focused().should("match", search);
			cy.wait("@mobileClear").its("response.statusCode").should("eq", 200);
			cy.get(".paperless-grid").should("be.visible");
			cy.contains(".paperless-card", fixture.title).should("exist");
		}
	});
});
