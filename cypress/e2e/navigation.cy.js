import { login, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const settingsPath = "/app/document-management";
const hub = { includeShadowDom: true };

function sidebarLink(title) {
	return cy.get(`.standard-sidebar-item .item-anchor[title="${title}"]`).filter(":visible");
}

describe("Dinext DMS navigation", () => {
	it("opens the console directly from My Documents and My Work", () => {
		login();
		visitDesk("/app/dinext");
		sidebarLink("My Documents").should("have.attr", "href", consolePath).click();
		cy.location("pathname").should("eq", consolePath);
		visitDesk("/app/dinext");
		cy.contains(
			`[data-dinext-section="My Work"] a[href="${consolePath}"]`,
			"My Documents",
			hub,
		).click();
		cy.location("pathname").should("eq", consolePath);
	});

	it("opens Document Management from both Settings links", () => {
		login("Administrator");
		visitDesk("/app/settings");
		cy.get('[item-name="Settings"] > .standard-sidebar-item button.drop-icon').click();
		cy.get('[item-parent="Settings"][item-name="Document Management"]')
			.find(`a[href="${settingsPath}"]`).should("be.visible").click();
		cy.location("pathname").should("eq", settingsPath);
		visitDesk("/app/settings");
		cy.contains(`[data-dinext-section="Workspaces"] a[href="${settingsPath}"]`, "Document Management", hub)
			.click();
		cy.location("pathname").should("eq", settingsPath);
	});

	it("replaces the old Documents workspace URL", () => {
		login();
		visitDesk("/app/documents");
		cy.location("pathname").should("eq", consolePath);
	});

	it("hides DMS and Settings links from a Desk user without either role", () => {
		login(Cypress.env("nonDmsActor") || "dms-no-role@example.test");
		visitDesk("/app/dinext");
		cy.get(".dinext-workspace-hub", hub).should("be.visible");
		cy.get(".standard-sidebar-section").should(($sections) => {
			expect($sections.find('[item-name="My Documents"]')).to.have.length(0);
			expect($sections.find('[item-name="Document Management"]')).to.have.length(0);
		});
		cy.contains(".dinext-workspace-hub a", "My Documents", hub).should("not.exist");
	});
});
