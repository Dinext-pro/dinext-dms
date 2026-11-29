import { loginDeskSession, visitDesk } from "../support/desk";

const footer = ".managed-sidebar .sidebar-footer";
const workflow = footer + " .dms-sidebar-workflow";
const help = workflow + ' [data-action="workflow-help"]';

function open(user, document, revision) {
	loginDeskSession(user);
	visitDesk("/app/document-management-console?" + new URLSearchParams({ document, revision }));
	cy.get("#dms-console-revision").should("have.value", revision);
}

describe("Workflow help in the DMS sidebar", () => {
	it("opens the standard diagram for the selected revision", () => {
		const { document, revision, user, state } = Cypress.env("dmsSidebarWorkflowHelp");
		open(user, document, revision);
		if (user !== "Administrator") {
			cy.get(workflow + " .dinext-workflow-transition").first().should("have.css", "column-gap", "4px");
		}
		cy.intercept("GET", "**/api/method/dinext_common.workflow_approval.diagram.get_workflow_diagram*").as("diagram");
		cy.get(help).should("have.attr", "aria-label", "Help").click();
		cy.wait("@diagram").then(({ request, response }) => {
			expect(new URL(request.url).searchParams.get("name")).to.equal(revision);
			expect(response.statusCode).to.equal(200);
		});
		cy.get(".dinext-workflow-diagram-dialog.show")
			.find(`.dinext-diagram-node[data-state="${state}"][data-current="true"]`).should("be.visible");
	});

	it("omits Help if a draft can be submitted directly", () => {
		const { document, revision } = Cypress.env("dmsSidebarLifecycle").direct;
		open("Administrator", document, revision);
		cy.get(workflow + ' [data-action="submit"]').should("be.visible");
		cy.get(help).should("not.exist");
	});
});
