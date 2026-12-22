import { expandDesktopSearch, login, visitDesk } from "../support/desk";

const base = "/app/document-management-console";
const fixture = Cypress.env("dmsSearchToolbar");
const editor = Cypress.env("dmsActor") || "dms-editor@example.test";
const view = ".saved-view-box select";
const search = ".paperless-toolbar .search-box input";
const sidebar = ".managed-sidebar";
const handle = ".paperless-main [role='separator']";
const picker = "#dms-console-revision";

function openDocument() {
	const revision = Cypress.env("dmsSidebarHeader").effective;
	const params = new URLSearchParams({ document: fixture.document, revision, query: fixture.title, page: 1 });
	visitDesk(base + "?" + params);
	cy.get(picker).should("have.value", revision);
}

function resize(key) {
	cy.get(handle).should("be.visible").focus().trigger("keydown", { key });
}

function expectWidth(width) {
	cy.get(sidebar).should(($panel) => expect($panel[0].getBoundingClientRect().width).to.be.closeTo(width, 1));
}

function expectView(name) {
	if (name) cy.get(view + " option:selected").should("have.text", name);
	else cy.get(view).should("have.value", "");
}

function saveView(name) {
	expandDesktopSearch();
	cy.get('.saved-view-box button[title="Save current view"]').click();
	cy.get('.modal:visible [data-fieldname="view_name"] input').clear().type(name);
	cy.contains(".modal:visible button", /^Submit$/).click();
	expectView(name);
}

function chooseView(name) {
	expandDesktopSearch();
	cy.get(view).select(name);
}

function deleteView(name) {
	chooseView(name);
	cy.get('.saved-view-box button[title="Delete saved view"]').click();
	cy.contains(".modal:visible button", "Yes").click();
	cy.get(view).should("not.contain.text", name);
}

function useDeskSession(user) {
	// Unload Desk before switching sid so its requests cannot restore the old session.
	cy.visit("/assets/frappe/js/frappe/ui/workspace_loading_skeleton.html", { log: false });
	const sid = Cypress.env("dmsSessions")?.[user];
	if (sid) {
		cy.clearCookie("sid", { log: false });
		cy.setCookie("sid", sid, { path: "/", hostOnly: true, httpOnly: true, log: false });
	} else {
		cy.request({
			method: "POST", url: "/api/method/login", log: false,
			body: { usr: user, pwd: Cypress.env("dmsPassword") },
		});
	}
	cy.request({ url: "/api/method/frappe.auth.get_logged_user", log: false }).its("body.message").should("eq", user);
	visitDesk(base);
	cy.window().its("frappe.session.user").should("eq", user);
}

describe("DMS saved view preferences", () => {
	it("restores each named width, the selected revision and the desktop split after mobile", () => {
		const suffix = Date.now();
		const narrow = "DMS-LOCAL-DEMO Narrow " + suffix;
		const wide = "DMS-LOCAL-DEMO Wide " + suffix;
		cy.viewport(1600, 900);
		login(editor);
		openDocument();
		expandDesktopSearch();
		cy.get('.view-toggles button[title="Table View"]').click().should("have.class", "active");
		resize("Home");
		expectWidth(480);
		saveView(narrow);
		resize("End");
		expectWidth(1120);
		saveView(wide);

		cy.reload();
		expectView(wide);
		cy.get(search).should("have.value", fixture.title);
		cy.get(picker).should("have.value", Cypress.env("dmsSidebarHeader").effective);
		cy.location("search").should("contain", "page=1");
		expectWidth(1120);

		chooseView(narrow);
		cy.get(sidebar).should("not.exist");
		cy.contains(".paperless-list table tbody tr", fixture.title).click();
		expectWidth(480);
		cy.viewport(390, 844);
		cy.reload();
		expectView(narrow);
		cy.get(sidebar).should(($panel) => {
			const panel = $panel[0];
			expect(panel.getBoundingClientRect().width).to.be.closeTo(panel.parentElement.clientWidth, 1);
		});
		cy.get(handle).should("not.be.visible");
		cy.viewport(1600, 900);
		expectWidth(480);

		chooseView("");
		cy.reload();
		expectView("");
		deleteView(wide);
		cy.reload();
		expectView("");
		deleteView(narrow);
	});

	it("restores whole Grid View columns and keeps an explicit query from the URL", () => {
		const name = "DMS-LOCAL-DEMO Grid " + Date.now();
		cy.viewport(1440, 900);
		login(editor);
		openDocument();
		resize("End");
		cy.get(".paperless-grid").then(($grid) => {
			const grid = $grid[0];
			const tracks = grid.ownerDocument.defaultView.getComputedStyle(grid).gridTemplateColumns;
			saveView(name);
			cy.reload();
			expectView(name);
			cy.get(".paperless-grid").should("have.css", "grid-template-columns", tracks);
			cy.get(picker).should("have.value", Cypress.env("dmsSidebarHeader").effective);
		});
		visitDesk(base + "?" + new URLSearchParams({ query: "DMS-LOCAL-DEMO explicit search" }));
		expectView("");
		cy.get(search).should("have.value", "DMS-LOCAL-DEMO explicit search");
		visitDesk(base);
		expectView(name);
		deleteView(name);
	});

	it("keeps separate preferences for two logins and a real Desk substitution in one browser", () => {
		const suffix = Date.now();
		const direct = "DMS-LOCAL-DEMO Direct " + suffix;
		const admin = "DMS-LOCAL-DEMO Administrator " + suffix;
		const deputy = "DMS-LOCAL-DEMO Deputy " + suffix;
		useDeskSession(editor);
		saveView(direct);

		useDeskSession("Administrator");
		expectView("");
		saveView(admin);
		cy.window().then((win) => win.frappe.call("frappe.core.doctype.user.user.impersonate", {
			user: editor, reason: "Synthetic saved view acceptance",
		}));
		cy.reload();
		cy.window().its("frappe.boot.user.impersonated_by").should("eq", "Administrator");
		cy.window().its("frappe.session.user").should("eq", editor);
		expectView("");
		cy.get(view).should("contain.text", direct).and("not.contain.text", admin);
		saveView(deputy);
		cy.reload();
		expectView(deputy);

		useDeskSession(editor);
		expectView(direct);
		deleteView(deputy);
		deleteView(direct);
		useDeskSession("Administrator");
		expectView(admin);
		deleteView(admin);
	});

	it("blocks a remembered view with unavailable filters and forgets a missing view", () => {
		const name = "DMS-LOCAL-DEMO Stale " + Date.now();
		cy.viewport(1440, 900);
		login(editor);
		visitDesk(base);
		saveView(name);
		cy.get(view).invoke("val").then((id) => {
			cy.intercept({ method: "GET", url: "**/api/method/dinext_dms.console.list_saved_views*", times: 1 }, (request) => {
				request.continue((response) => {
					response.body.message.find((row) => row.name === id).filters = null;
				});
			});
			cy.reload();
			expectView(name);
			cy.contains(".paperless-app [role='status']", "One or more saved filters are unavailable.").should("be.visible");
			cy.get(".paperless-card").should("not.exist");

			cy.window().then((win) => win.frappe.call("dinext_dms.console.delete_saved_view", { view: id }));
			cy.reload();
			expectView("");
			cy.window().should((win) => {
				expect(Object.values(win.frappe.get_cookies())).not.to.include(id);
			});
		});
	});
});
