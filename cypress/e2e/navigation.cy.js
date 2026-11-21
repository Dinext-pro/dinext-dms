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
		).should("contain.text", "Find documents and view their revisions.").click();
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
			.should("contain.text", "Manage document categories and tags.").click();
		cy.location("pathname").should("eq", settingsPath);
	});

	it("shows both card titles and descriptions in Russian", () => {
		login("Administrator");
		cy.intercept("POST", "**/api/method/dinext_common.workspace_hub.get_workspace_hub", (request) => {
			request.query._lang = "ru";
		});
		visitDesk("/app/dinext?_lang=ru");
		cy.contains(`[data-dinext-section="My Work"] a[href="${consolePath}"]`, "Мои документы", hub)
			.should("contain.text", "Находите документы и просматривайте их редакции.");
		visitDesk("/app/settings?_lang=ru");
		cy.contains(`[data-dinext-section="Workspaces"] a[href="${settingsPath}"]`, "Управление документами", hub)
			.should("contain.text", "Настраивайте категории и теги документов.");
	});

	it("opens attachment import from Document Management and no longer offers it in the console", () => {
		login();
		visitDesk(consolePath);
		cy.get(".paperless-toolbar").should("be.visible").and("not.contain.text", "Add from Dinext Attachments");
		visitDesk(settingsPath);
		cy.contains(".shortcut-widget-box", "Add from Dinext Attachments").click();
		cy.location("pathname").should("eq", "/app/dinext-attachments");
		cy.get(".dinext-attachments").should("be.visible");

		login(Cypress.env("nonDmsActor") || "dms-no-role@example.test");
		cy.request({
			method: "POST",
			url: "/api/method/frappe.desk.desktop.get_desktop_page",
			body: { page: JSON.stringify({ name: "Document Management", title: "Document Management", public: 1 }) },
		}).its("body.message.shortcuts.items").should((items) => {
			expect(items.some((item) => item.link_to === "dinext-attachments")).to.equal(false);
		});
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
