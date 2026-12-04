import { expandDesktopSearch, login, visitDesk } from "../support/desk";

const fixture = Cypress.env("dmsSearchToolbar");
const url = "/app/document-management-console";
const main = ".paperless-main";
const sidebar = ".managed-sidebar";
const handle = main + " [role='separator']";
const grid = ".paperless-grid";
const picker = "#dms-console-revision";

function openDocument(width) {
	cy.viewport(width, 900);
	login();
	visitDesk(url + "?" + new URLSearchParams({document: fixture.document, query: fixture.title}));
	cy.get(picker).should("have.value", Cypress.env("dmsSidebarHeader").effective);
}

function selectView(name) {
	expandDesktopSearch();
	cy.get(".view-toggles button[title='" + name + "']").click().should("have.class", "active");
}

function key(name) {
	cy.get(handle).should("be.visible").focus().trigger("keydown", {key: name});
}

function columns($grid) {
	const node = $grid[0];
	return node.ownerDocument.defaultView.getComputedStyle(node).gridTemplateColumns.split(/\s+/).map(parseFloat);
}

function checkGrid(cardSize) {
	cy.get(grid).should(($grid) => {
		const node = $grid[0];
		const styles = node.ownerDocument.defaultView.getComputedStyle(node);
		const tracks = columns($grid);
		const width = tracks.length * cardSize + (tracks.length - 1) * parseFloat(styles.columnGap);
		expect(tracks.length).to.be.at.least(1);
		for (const size of tracks) expect(size, "fixed column width").to.be.closeTo(cardSize, 0.2);
		expect(node.getBoundingClientRect().width, "grid width for whole columns").to.be.closeTo(width, 1);
		expect(node.querySelector(".paperless-card").getBoundingClientRect().height, "card height").to.be.closeTo(cardSize, 0.2);
		const panel = node.closest(main).querySelector(sidebar).getBoundingClientRect();
		const screen = node.ownerDocument.defaultView.innerWidth;
		expect(panel.width / screen).to.be.within(0.299, 0.701);
	});
}

function dragDivider(distance) {
	cy.get(handle).should("be.visible").then(($handle) => {
		const element = $handle[0];
		const frame = window.parent.document.querySelector("iframe.aut-iframe, iframe[data-cy=aut-iframe]");
		expect(frame, "Cypress application frame").to.exist;
		const viewport = frame.getBoundingClientRect();
		const bar = element.getBoundingClientRect();
		const scale = viewport.width / frame.offsetWidth;
		const x = viewport.left + (bar.left + bar.width / 2) * scale;
		const y = viewport.top + (bar.top + bar.height / 2) * scale;
		// Browser mouse events let the separator acquire real pointer capture.
		const mouse = (type, offset, buttons) => Cypress.automation("remote:debugger:protocol", {
			command: "Input.dispatchMouseEvent",
			params: { type, x: x + offset * scale, y, button: type === "mouseMoved" ? "none" : "left", buttons, clickCount: 1 },
		});
		return mouse("mousePressed", 0, 1)
			.then(() => {
				expect(element.hasAttribute("data-dms-dragging"), "divider captured the pointer").to.equal(true);
				return mouse("mouseMoved", distance, 1);
			})
			.then(() => mouse("mouseReleased", distance, 0));
	});
}

describe("DMS sidebar width", () => {
	it("snaps Grid View to whole columns when dragged and restores the chosen width on reopen", () => {
		openDocument(1280);
		cy.get(handle).should("be.visible").and("have.attr", "aria-orientation", "vertical");
		key("End");
		cy.get(grid).then(($grid) => {
			const tracks = columns($grid);
			const cardSize = tracks[0];
			expect(cardSize).to.be.within(220, 320);
			checkGrid(cardSize);
			dragDivider(cardSize + 20);
			cy.get(grid).should(($changed) => expect(columns($changed).length).to.be.greaterThan(tracks.length));
			checkGrid(cardSize);

			cy.get(sidebar).then(($panel) => {
				const width = $panel[0].getBoundingClientRect().width;
				cy.get(sidebar + " .btn-close-sidebar").click();
				cy.get(handle).should("not.exist");
				cy.contains(grid + " .doc-title", fixture.title).click();
				cy.get(sidebar).should(($reopened) => expect($reopened[0].getBoundingClientRect().width).to.be.closeTo(width, 1));
			});
			checkGrid(cardSize);
		});
	});

	it("sets the exact 30–70% keyboard limits in List Cards and Table View", () => {
		openDocument(1600);
		for (const view of ["List Cards", "Table View"]) {
			selectView(view);
			key("Home");
			cy.get(sidebar).should(($panel) => expect($panel[0].getBoundingClientRect().width).to.be.closeTo(480, 1));
			key("End");
			cy.get(sidebar).should(($panel) => expect($panel[0].getBoundingClientRect().width).to.be.closeTo(1120, 1));
			cy.get(handle).should("have.attr", "aria-valuenow", "70");
			key("ArrowRight");
			cy.get(sidebar).should(($panel) => expect($panel[0].getBoundingClientRect().width).to.be.within(1056, 1119));
			cy.get(picker).should("have.value", Cypress.env("dmsSidebarHeader").effective);
		}
	});

	it("keeps the full sidebar on a mobile screen and restores the desktop split", () => {
		openDocument(1280);
		selectView("Table View");
		key("End");
		for (const width of [992, 390, 320]) {
			cy.viewport(width, 844);
			cy.get(main).find("[role='separator']:visible").should("not.exist");
			cy.get(".paperless-content").should("not.be.visible");
			cy.get(main).should(($main) => {
				const node = $main[0];
				expect(node.querySelector(sidebar).getBoundingClientRect().width).to.be.closeTo(node.getBoundingClientRect().width, 1);
				expect(node.ownerDocument.documentElement.scrollWidth).to.be.at.most(width);
			});
		}
		cy.viewport(1440, 900);
		cy.get(handle).should("be.visible");
		cy.get(sidebar).should(($panel) => expect($panel[0].getBoundingClientRect().width).to.be.closeTo(1008, 1));
	});
});
