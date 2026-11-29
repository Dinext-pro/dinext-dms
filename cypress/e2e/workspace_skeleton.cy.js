import { loginDeskSession, visitDesk } from "../support/desk";

const themes = ["light", "dark"];

function setTheme(theme) {
	cy.window().then((win) => win.frappe.ui.set_theme(theme));
	cy.get("html").should("have.attr", "data-theme", theme);
}

function workspaceSkeletonStyles() {
	return cy.window().then((win) => {
		const workspace = win.frappe.workspace;
		workspace.create_page_skeleton();
		try {
			const cards = workspace.body.find(".workspace-skeleton .skeleton-card").toArray();
			expect(cards.length, "Workspace skeleton cards").to.be.greaterThan(0);
			return cards.map((card) => {
				const { aspectRatio, borderTopWidth, paddingTop, height } = win.getComputedStyle(card);
				return { aspectRatio, borderTopWidth, paddingTop, height };
			});
		} finally {
			workspace.remove_page_skeleton();
		}
	});
}

describe("Workspace loading after visiting Document Management Console", () => {
	it("keeps the same Workspace placeholders in both Desk themes", () => {
		loginDeskSession("Administrator");
		visitDesk("/app/dinext");
		cy.get(".dinext-workspace-hub", { includeShadowDom: true }).should("be.visible");

		const baseline = {};
		for (const theme of themes) {
			setTheme(theme);
			workspaceSkeletonStyles().then((styles) => {
				baseline[theme] = styles;
			});
		}

		cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*", (request) => {
			request.continue((response) => response.setDelay(2000));
		}).as("documents");
		cy.window().then((win) => {
			win.frappe.set_route("document-management-console");
		});
		cy.get(".paperless-app .skeleton-grid .skeleton-card").first()
			.should("be.visible")
			.and("have.css", "aspect-ratio", "1 / 1")
			.and("have.css", "border-top-width", "1px");
		cy.wait("@documents").its("response.statusCode").should("eq", 200);

		cy.window().then((win) => {
			win.frappe.set_route("dinext");
		});
		cy.location("pathname").should("eq", "/app/dinext");
		cy.get(".dinext-workspace-hub", { includeShadowDom: true }).should("be.visible");
		for (const theme of themes) {
			setTheme(theme);
			workspaceSkeletonStyles().then((styles) => {
				expect(styles, `Workspace skeleton after visiting DMS in ${theme} mode`).to.deep.equal(baseline[theme]);
			});
		}
	});
});
