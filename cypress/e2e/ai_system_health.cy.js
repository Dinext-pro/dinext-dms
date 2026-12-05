import { loginDeskSession, visitDesk } from "../support/desk";

describe("Dinext AI diagnostics", () => {
    it("reports the configured Dinext connections and index in the standard health dialog", () => {
        loginDeskSession("Administrator");
        cy.intercept("**/api/method/document_management.frappe_document_management.doctype.document_management_settings.document_management_settings.check_system_health").as("systemHealth");
        visitDesk("/app/document-management-settings/Document%20Management%20Settings");
        cy.window().should(win => {
            expect(win.cur_frm?.fields_dict.custom_dinext_ai_options).to.exist;
        }).then(win => new Cypress.Promise(resolve => win.frappe.after_ajax(resolve)));
        cy.window().then(win => {
            const group = '.inner-group-button[data-label="' + encodeURIComponent(win.__("Maintenance")) + '"]';
            const action = '.dropdown-item[data-label="' + encodeURIComponent(win.__("Check System Health")) + '"]';
            cy.get(group + " > button:visible").should("have.length", 1).click();
            cy.get(group + " " + action + ":visible").should("have.length", 1).click();
        });
        cy.wait("@systemHealth").its("response.body.message").should(health => {
            expect(health.endpoints.chat).to.have.property("ok");
            expect(health.endpoints.embedding).to.have.property("ok");
            expect(health.rag_index).to.have.property("valid");
            expect(health.binaries).to.have.property("tesseract");
            expect(health).to.have.property("folder_ingestion");
            expect(JSON.stringify(health)).not.to.match(/api_key|authorization/i);
        });
        cy.window().then(win => {
            cy.contains(".modal:visible h5", win.__("Dinext AI Connections")).should("be.visible");
            cy.contains(".modal:visible p", win.__("Dinext Semantic Index")).should("be.visible");
            cy.contains(".modal:visible h5", win.__("Storage & Ingestion")).should("be.visible");
        });
    });
});
