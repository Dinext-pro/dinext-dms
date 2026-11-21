import { login, visitDesk } from "../support/desk";

const usersMethod = "**/api/method/dinext_deputies.api.get_delegatable_users";
const menu = ".navbar .delegation-menu";

describe("Desk delegation menu with the DMS console", () => {
	beforeEach(() => login("Administrator"));

	it("loads the menu once when /app restores the DMS console and keeps it on route changes", () => {
		cy.intercept("POST", usersMethod).as("users");
		cy.visit("/app", {
			onBeforeLoad(win) {
				win.localStorage.setItem("session_last_route", "document-management-console");
			},
		});
		cy.location("pathname").should("eq", "/app/document-management-console");
		cy.get(".paperless-toolbar").should("be.visible");
		cy.get(menu).should("have.length", 1).find("button[data-toggle='dropdown']").first().click();
		cy.get(menu).find(".dropdown-menu").should("be.visible").find(".dropdown-item").should("have.length.above", 0);
		cy.wait("@users").its("response.statusCode").should("eq", 200);

		cy.window().then((win) => win.frappe.set_route("dinext"));
		cy.location("pathname").should("eq", "/app/dinext");
		cy.get(menu).should("have.length", 1);
		cy.window().then((win) => win.frappe.set_route("document-management-console"));
		cy.location("pathname").should("eq", "/app/document-management-console");
		cy.get(menu).should("have.length", 1);
		cy.get("@users.all").should("have.length", 1);
	});

	it("loads the same menu on direct entry to Dinext", () => {
		visitDesk("/app/dinext");
		cy.get(menu).should("have.length", 1);
	});
});
