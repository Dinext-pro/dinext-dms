import { login, visitDesk } from "../support/desk";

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
		cy.wait("@failedThumbnail");
		cy.contains(".paperless-card", fixture.pdf).find(icon).should("be.visible");
		cy.contains(".paperless-card", fixture.pdf).find(thumbnail).should("not.exist");
	});
});
