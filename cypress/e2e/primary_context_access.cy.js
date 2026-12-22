import { loginDeskSession, visitDesk } from "../support/desk";

const option = "custom_dinext_allow_without_primary_read";
const settingsPath = "/app/document-management-settings/Document%20Management%20Settings";
const consolePath = "/app/document-management-console";
const sidebar = ".paperless-sidebar";

function setMode(enabled) {
    loginDeskSession("Administrator");
    visitDesk(settingsPath);
    cy.get(`[data-fieldname="${option}"] input[type="checkbox"]`).should("exist");
    cy.window().should(win => {
        expect(win.cur_frm?.doc?.doctype).to.eq("Document Management Settings");
    }).then(win => {
        const value = Number(enabled);
        if (Number(win.cur_frm.doc[option] || 0) !== value) {
            return win.cur_frm.set_value(option, value).then(() => win.cur_frm.save());
        }
    });
    cy.window().should(win => {
        expect(Number(win.cur_frm.doc[option] || 0)).to.eq(Number(enabled));
    });
}

function openRevision(user, fixture) {
    loginDeskSession(user);
    cy.intercept({
        method: "GET", pathname: "/api/method/dinext_dms.console.open_document",
        query: { document: fixture.document, revision: fixture.revision, sidebar: "1" }, times: 1,
    }).as("primaryAccessCard");
    const { document, revision } = fixture;
    visitDesk(consolePath + "?" + new URLSearchParams({ document, revision }));
    return cy.wait("@primaryAccessCard").its("response");
}

describe("DMS access without primary record read permission", () => {
    const fixture = () => Cypress.env("dmsPrimaryContextAccess");

    beforeEach(() => {
        expect(fixture(), "primary context access fixture").to.be.an("object");
    });

    after(() => {
        if (fixture()) setMode(fixture().initial);
    });

    it("opens the published revision only while independent access is on and hides the Project", () => {
        const data = fixture();
        setMode(false);
        openRevision(data.reader, data).its("statusCode").should("be.oneOf", [403, 404]);

        setMode(true);
        openRevision(data.reader, data).then(response => {
            expect(response.statusCode).to.eq(200);
            expect(response.body.message.selected_revision).to.eq(data.revision);
            expect(response.body.message.primary_context).to.be.null;
            expect(JSON.stringify(response.body.message)).not.to.include(data.project);
        });
        cy.get(sidebar).should("be.visible").and("not.contain.text", data.project);
        cy.request({ url: "/api/resource/Project/" + encodeURIComponent(data.project), failOnStatusCode: false })
            .its("status").should("be.oneOf", [403, 404]);

        setMode(false);
        openRevision(data.reader, data).its("statusCode").should("be.oneOf", [403, 404]);
    });

    it("lets the recipient complete acknowledgment with access to DMS alone", () => {
        const data = fixture();
        setMode(true);
        openRevision(data.editor, data).its("statusCode").should("eq", 200);
        cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("startAcknowledgment");
        cy.window().then(win => {
            const title = win.__("Request Document Acknowledgment");
            cy.get(`${sidebar} button[data-action^="vote-"][aria-label="${title}"]`).should("be.visible").click();
        });
        cy.wait("@startAcknowledgment").its("response.body.message.reference_name").should("eq", data.revision);

        setMode(false);
        openRevision(data.reader, data).its("statusCode").should("be.oneOf", [403, 404]);
        setMode(true);
        openRevision(data.reader, data).its("statusCode").should("eq", 200);
        cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("acknowledge");
        cy.window().then(win => {
            const title = win.__("Acknowledge Document Revision");
            cy.get(`${sidebar} button[data-action^="vote-"][aria-label="${title}"]`).should("be.visible").click();
        });
        cy.wait("@acknowledge").its("response.body.message.transitioned").should("eq", true);
        cy.window().then(win => {
            cy.get("#dms-console-revision option:checked").should("contain.text", win.__("Acknowledgment Completed"));
        });
    });
});
