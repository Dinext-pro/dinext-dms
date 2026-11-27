import { expandDesktopSearch, login, visitDesk } from "../support/desk";

const fixture = Cypress.env("dmsGridThumbnails");
const consolePath = "/app/document-management-console";
const grid = ".paperless-grid";
const thumbnail = ".dms-grid-thumbnail";
const icon = ".doc-icon-wrapper";

function openGrid(query) {
	login();
	visitDesk(consolePath);
	cy.get('.view-toggles button[title="Grid View"]').click();
	cy.get(".paperless-toolbar .search-box input").clear().type(query);
}

describe("Document thumbnails in Grid View", () => {
	it("fits three 220 px columns and shows page one of the displayed revision in both themes", () => {
		cy.viewport(1280, 720);
		openGrid(fixture.pdf.split(" ").at(-1));
		cy.get(grid).then(($grid) => $grid.css("width", "700px")).should(($grid) => {
			const columns = $grid[0].ownerDocument.defaultView.getComputedStyle($grid[0]).gridTemplateColumns;
			expect(columns.split(" ")).to.have.length(3);
			for (const column of columns.split(" ")) expect(parseFloat(column)).to.be.at.least(220);
		}).then(($grid) => $grid.css("width", ""));

		for (const theme of ["light", "dark"]) {
			cy.window().then((win) => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			const card = () => cy.contains(".paperless-card", fixture.pdf);
			card().find(thumbnail).should(($image) => {
				const image = $image[0];
				expect(image.naturalWidth).to.be.greaterThan(0);
				const url = new URL(image.src);
				expect(url.searchParams.get("revision")).to.equal(fixture.effective);
				expect(url.searchParams.get("representation")).to.equal("thumbnail");

				const canvas = image.ownerDocument.createElement("canvas");
				canvas.width = canvas.height = 1;
				const context = canvas.getContext("2d");
				context.drawImage(image, 0, 0, 1, 1);
				const [red, green, blue] = context.getImageData(0, 0, 1, 1).data;
				expect(red).to.be.greaterThan(240);
				expect(green).to.be.lessThan(15);
				expect(blue).to.be.lessThan(15);
			});
			card().find(icon).should("not.be.visible");
			card().should("have.css", "opacity", "1");
			cy.contains(".paperless-card", fixture.text).find(icon).should("be.visible");
			cy.screenshot(`grid-thumbnail-${theme}`, { disableTimersAndAnimations: false });
		}
		cy.contains(".paperless-card", fixture.pdf).click();
		cy.get("#dms-console-revision option:checked").should("have.value", fixture.effective);
		cy.get("#dms-console-revision option").should("have.length", 2);
		expandDesktopSearch();
		cy.get('.view-toggles button[title="List Cards"]').click();
		cy.contains(".paperless-large-card", fixture.pdf).find(thumbnail).should("not.exist");
	});

	it("keeps the file icon without a PDF and after a thumbnail request fails", () => {
		openGrid(fixture.text);
		cy.contains(".paperless-card", fixture.text).find(icon).should("be.visible");
		cy.contains(".paperless-card", fixture.text).find(thumbnail).should("not.exist");

		cy.intercept({
			method: "GET",
			pathname: "/api/method/dinext_dms.api.read_revision",
			query: { revision: fixture.effective, representation: "thumbnail" },
		}, { statusCode: 404 }).as("failedThumbnail");
		cy.get(".paperless-toolbar .search-box input").clear().type(fixture.pdf);
		cy.wait("@failedThumbnail", { requestTimeout: 60000 });
		cy.contains(".paperless-card", fixture.pdf).find(icon).should("be.visible");
		cy.contains(".paperless-card", fixture.pdf).find(thumbnail).should("not.exist");
	});
});

describe("Grid View layout with an open document", () => {
	const content = ".paperless-content";
	const sidebar = ".managed-sidebar";
	const close = ".btn-close-sidebar";

	function checkCardSize(size) {
		cy.contains(".paperless-card", fixture.pdf).should(($card) => {
			const { width, height } = $card[0].getBoundingClientRect();
			expect(width, "card width").to.be.closeTo(size, 0.5);
			expect(height, "card height").to.be.closeTo(size, 0.5);
		});
	}

	it("keeps square cards at desktop sizes and gives the sidebar the remaining width", () => {
		cy.viewport(1280, 900);
		openGrid(fixture.pdf);

		for (const [width, size, columns] of [[1280, 220, 2], [1600, 240, 2], [2048, 300, 3], [2560, 300, 4]]) {
			cy.viewport(width, 900);
			checkCardSize(size);
			cy.contains(".paperless-card", fixture.pdf).click();
			cy.get("#dms-console-revision").should("have.value", fixture.effective);
			checkCardSize(size);
			cy.get(grid).should(($grid) => {
				const tracks = $grid[0].ownerDocument.defaultView.getComputedStyle($grid[0]).gridTemplateColumns;
				expect(tracks.trim().split(/\s+/)).to.deep.equal(Array(columns).fill(`${size}px`));
			});
			cy.get(".paperless-main").should(($main) => {
				const main = $main[0].getBoundingClientRect();
				const list = $main.find(content)[0].getBoundingClientRect();
				const panel = $main.find(sidebar)[0].getBoundingClientRect();
				expect(panel.left - list.right, "gap between grid and sidebar").to.be.within(0, 20);
				expect(main.right - panel.right, "remaining space after sidebar").to.be.within(0, 5);
			});
			if (width === 1280) {
				cy.get(".paperless-app").screenshot("grid-sidebar-desktop", { disableTimersAndAnimations: false });
			}
			cy.get(sidebar).find(close).click();
			cy.get(sidebar).should("not.exist");
			checkCardSize(size);
		}
	});

	it("fills the console on mobile and restores the same grid when closed", () => {
		cy.viewport(390, 844);
		login();
		visitDesk(consolePath);
		const search = ".paperless-toolbar .search-box input";
		cy.get(search).type(fixture.pdf);
		for (const width of [390, 320]) {
			cy.viewport(width, 844);
			checkCardSize(220);
			cy.contains(".paperless-card", fixture.pdf).click();
			cy.get(content).should("not.be.visible");
			cy.get("#dms-console-revision").should("have.value", fixture.effective);
			cy.get(".paperless-main").should(($main) => {
				const main = $main[0].getBoundingClientRect();
				const panel = $main.find(sidebar)[0].getBoundingClientRect();
				expect(panel.width, "sidebar width").to.be.closeTo(main.width, 1);
				expect(panel.right, "sidebar right edge").to.be.at.most(width);
				expect($main[0].ownerDocument.documentElement.scrollWidth, "page width").to.be.at.most(width);
			});
			if (width === 390) {
				cy.get(sidebar).screenshot("grid-sidebar-mobile", { disableTimersAndAnimations: false });
			}
			cy.get(sidebar).find(close).should("be.visible").click();
			cy.get(search).should("have.value", fixture.pdf);
			checkCardSize(220);
		}
	});
});
