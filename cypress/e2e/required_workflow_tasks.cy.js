import { expandDesktopSearch, loginDeskSession, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const picker = "#dms-console-revision";
const marker = ".doc-action-marker";
const myTasks = ".paperless-toolbar [data-dms-my-tasks]";
const layouts = [
	["Grid View", ".paperless-card"],
	["List Cards", ".paperless-large-card"],
	["Table View", ".paperless-list tbody tr"],
];

function openCatalog(user, query, title) {
	loginDeskSession(user);
	visitDesk(consolePath + "?" + new URLSearchParams({ query }));
	expandDesktopSearch();
	cy.get('.view-toggles button[title="Grid View"]').click();
	cy.contains(".paperless-card", title).should("be.visible");
}

function requiredTasks(query) {
	cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*", (request) => {
		const filters = JSON.parse(request.query.filters || "{}");
		if (filters.my_approvals && filters.query === query) request.alias = "requiredTasks";
	});
	expandDesktopSearch();
	cy.get(myTasks).should("have.attr", "aria-pressed", "false").click();
	cy.get(myTasks).should("have.attr", "aria-pressed", "true");
	return cy.wait("@requiredTasks").its("response.body.message.items");
}

describe("Required Workflow tasks in the DMS catalog", () => {
	it("keeps optional withdrawal in the sidebar and omits it from the marker and My Tasks", () => {
		const { author, query, withdrawal, withdrawAction } = Cypress.env("dmsRevisionExit");
		openCatalog(author, query, withdrawal.title);
		cy.contains(".paperless-card", withdrawal.title).find(marker).should("not.exist");
		requiredTasks(query).should("be.empty");

		const { document, revision } = withdrawal;
		visitDesk(consolePath + "?" + new URLSearchParams({ document, revision }));
		cy.get(picker).should("have.value", revision);
		cy.get(`.dms-sidebar-workflow [data-action^="vote-"][aria-label="${withdrawAction}"]`).should("be.visible");
	});

	it("shows and opens the required assignment in each view and in My Tasks", () => {
		const { reviewer, query, withdrawal } = Cypress.env("dmsRevisionExit");
		const { title, workingTitle, effective, revision } = withdrawal;
		openCatalog(reviewer, query, title);
		cy.contains(".paperless-card", title).click();
		cy.get(picker).should("have.value", effective);

		for (const theme of ["dark", "light"]) {
			cy.window().then(win => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			for (const [view, row] of layouts) {
				expandDesktopSearch();
				cy.get(`.view-toggles button[title="${view}"]`).click();
				cy.contains(row, title).find(marker).should("be.visible").click();
				cy.get(picker).should("have.value", revision);
			}
		}

		requiredTasks(query).should(items => {
			expect(items.map(({name}) => name)).to.deep.equal([revision]);
		});
		cy.contains(".paperless-list tbody tr", workingTitle).click();
		cy.get(picker).should("have.value", revision);
	});
});
