import { loginDeskSession, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const filePath = "/api/method/document_management.frappe_document_management.utils.document_sharing.download_shared_document";
const viewer = "#shared-document-viewer";

function openSharing(fixture, fromListRoute = false) {
    if (fromListRoute) {
        visitDesk("/app/document/" + fixture.document + "?" + new URLSearchParams({revision: fixture.revision}));
        cy.location("pathname").should("eq", consolePath);
        cy.get("#dms-console-revision option:checked").should("have.value", fixture.revision);
    } else {
        visitDesk(consolePath + "?" + new URLSearchParams({ document: fixture.document }));
        cy.get("#dms-console-revision option:checked").should("have.value", fixture.revision);
    }
    cy.get('button[data-action="external-links"]').click();
    return cy.get(".modal:visible").contains(".modal-title", "External share links").closest(".modal");
}

function guestRequest(url, options = {}) {
    return cy.request({
        url, log: false, failOnStatusCode: false, followRedirect: false, ...options,
    });
}

describe("Native DMS external links", () => {
    it("publishes the selected revision as a guest PDF and stops serving it after revocation", () => {
        const fixture = Cypress.env("dmsNativeTools").share;
        let sharePath;
        let token;
        let shareName;

        loginDeskSession("Administrator");
        openSharing(fixture).as("shareDialog");
        cy.get("@shareDialog").find('select[data-fieldname="file_version"]').should("have.value", "Searchable PDF");
        cy.intercept("POST", "**/api/method/dinext_dms.sharing.create_share_link").as("createShareLink");
        cy.window({ log: false }).then({ log: false }, (win) => {
            if (win.navigator.clipboard) {
                cy.stub(win.navigator.clipboard, "writeText").rejects(new Error("Clipboard permission denied"));
            }
        });
        cy.get("@shareDialog").contains("button", "Create and copy link").click();
        cy.wait("@createShareLink", { log: false }).then(({ response }) => {
            expect(response.statusCode, "issue link").to.equal(200);
            const message = response.body.message;
            expect(Boolean(message?.url), "server returned the guest URL").to.equal(true);
            shareName = message.name;
            const shared = new URL(message.url);
            sharePath = shared.pathname + shared.search;
            token = shared.searchParams.get("token");
            expect(Boolean(token), "URL contains a bearer token").to.equal(true);
        });
        cy.get("@shareDialog").find('input[data-fieldname="created_link"]', { log: false })
            .should(($input) => {
                expect($input.prop("readOnly"), "can copy the generated URL manually").to.equal(true);
                expect(new URL($input.val()).searchParams.get("token") === token, "same issued link").to.equal(true);
            });
        cy.clearAllCookies();
        cy.then(() => cy.visit(sharePath, { log: false }));
        cy.get(viewer).should("have.attr", "aria-busy", "false");
        cy.get(viewer).find("iframe").should("have.attr", "sandbox", "allow-scripts");
        cy.get(".shared-document-download").should("not.exist");

        cy.then(() => guestRequest(filePath, { qs: { token, download: 0 }, encoding: "binary" }))
            .then(({ status, body, headers }) => {
                expect(status).to.equal(200);
                expect(headers["content-type"]).to.equal("application/pdf");
                expect(headers["cache-control"]).to.equal("private, no-store");
                expect(body).to.match(/^%PDF-/);
            });
        cy.then(() => guestRequest(filePath, { qs: { token, download: 1 } }))
            .its("status").should("eq", 403);

        loginDeskSession("Administrator");
        openSharing(fixture, true).then(($modal) => {
            const selector = `.revoke-share-link[data-name="${CSS.escape(shareName)}"]`;
            cy.intercept("POST", "**/api/method/dinext_dms.sharing.revoke_share_link").as("revokeLink");
            cy.wrap($modal).find(selector).click();
            cy.wait("@revokeLink", {log: false}).its("response.statusCode").should("eq", 200);
            cy.get(".modal:visible").find(selector).should("not.exist");
        });
        cy.clearAllCookies();
        cy.then(() => guestRequest(sharePath)).its("status").should("eq", 403);
        cy.then(() => guestRequest(filePath, { qs: { token, download: 0 } }))
            .its("status").should("eq", 403);
    });
});
