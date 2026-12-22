import { expandDesktopSearch, impersonateDeskUser, loginDeskSession, visitDesk } from "../support/desk";

const path = "/app/document-management-console";
const editor = "dms-editor@example.test";
const reader = "dms-reader@example.test";
const reviewer = "dms-reviewer-1@example.test";
const picker = "#dms-console-revision";

function voteButton(label) {
    return cy.window().then(win =>
        cy.get(`.paperless-sidebar button[data-action^="vote-"][aria-label="${win.__(label)}"]`));
}

function openAssigned(user, fixture, impersonate = false) {
    if (impersonate) {
        impersonateDeskUser({ email: user, label: user, reason: "Synthetic DMS acknowledgment acceptance" });
    } else {
        loginDeskSession(user);
    }
    visitDesk(path);
    expandDesktopSearch();
    cy.get(".paperless-toolbar .search-box input").clear().type(fixture.document);
    cy.intercept({
        method: "GET",
        pathname: "/api/method/dinext_dms.console.open_document",
        query: { document: fixture.document, revision: fixture.revision, sidebar: "1" },
        times: 1,
    }).as("assignedRevision");
    cy.contains(".paperless-card", fixture.title).find(".doc-action-marker").should("be.visible").click();
    cy.wait("@assignedRevision").then(({ response }) => {
        expect(response.statusCode).to.eq(200);
        expect(response.body.message.selected_revision).to.eq(fixture.revision);
        expect(response.body.message.effective.name).to.eq(fixture.revision);
    });
    cy.get(picker).should("have.value", fixture.revision);
    cy.location("search").should("include", `revision=${fixture.revision}`);
}

function recordReading() {
    voteButton("Record reading").click();
    cy.window().then(win => {
        cy.contains(".modal:visible button", win.__("Apply")).should("be.disabled");
        cy.get(".modal:visible [data-fieldname='comment'] textarea").type("Policy read").blur();
        cy.contains(".modal:visible button", win.__("Apply")).click();
    });
    cy.wait("@noticeVote").its("response.statusCode").should("eq", 200);
}

function assertStage(label) {
    cy.window().then(win => cy.get(`${picker} option:checked`).should("contain.text", win.__(label)));
}

describe("Configured acknowledgment in the Documents console", () => {
    it("opens the superseded revision from its digest link with no actions", () => {
        const fixture = Cypress.env("dmsConfiguredAcknowledgment");
        expect(fixture.successor, "fixture has a separately published successor").to.be.a("string");
        loginDeskSession(reader);
        cy.intercept({
            method: "GET",
            pathname: "/api/method/dinext_dms.console.open_document",
            query: { document: fixture.document, revision: fixture.revision, sidebar: "1" },
            times: 1,
        }).as("digestRevision");
        cy.intercept("GET", "**/api/method/dinext_dms.console.get_revision_actions?*").as("revisionActions");
        visitDesk(path + "?" + new URLSearchParams({ document: fixture.document, revision: fixture.revision }));
        cy.wait("@digestRevision").its("response.body.message.selected_revision").should("eq", fixture.revision);
        cy.wait("@revisionActions").its("response.body.message").should("deep.equal", []);
        cy.get(picker).should("have.value", fixture.revision);
        assertStage("Superseded");
        assertStage("Read the policy");
    });

    it("starts and completes the configured actions on the effective successor", () => {
        const fixture = Cypress.env("dmsConfiguredAcknowledgment");
        expect(fixture, "seed_configured_acknowledgment output").to.be.an("object");
        const current = { ...fixture, revision: fixture.successor };
        cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("noticeVote");
        loginDeskSession(editor);
        visitDesk(path + "?" + new URLSearchParams({ document: current.document, revision: current.revision }));
        voteButton("Issue notices").should("be.visible").click();
        cy.wait("@noticeVote").its("response.body.message.reference_name").should("eq", current.revision);

        openAssigned(reader, current);
        recordReading();
        assertStage("Read the policy");
        voteButton("Record reading").should("not.exist");

        openAssigned(reviewer, current, true);
        recordReading();
        assertStage("Confirm training");
        voteButton("Record training").should("not.exist");

        openAssigned(reader, current);
        voteButton("Record training").click();
        cy.wait("@noticeVote").its("response.statusCode").should("eq", 200);
        assertStage("Receipt filed");
        voteButton("Record training").should("not.exist");
    });
});
