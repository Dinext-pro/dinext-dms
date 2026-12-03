import { loginDeskSession, visitDesk } from "../support/desk";

describe("Managed document search index", () => {
    it("queues a rebuild from the administrator's settings form", () => {
        loginDeskSession("Administrator");
        cy.intercept("POST", "**/api/method/dinext_dms.semantic.enqueue_rebuild_index", {
            statusCode: 200, body: { message: null },
        }).as("queueIndex");
        visitDesk("/app/document-management-settings");
        cy.window().should(win => {
            expect(win.cur_frm?.doc?.name).to.equal("Document Management Settings");
            expect(win.cur_frm?.script_manager).to.exist;
        }).then(async win => {
            const form = win.cur_frm;
            await win.frappe.after_ajax();
            if (!form.doc.enable_semantic_search) {
                // Exercise the enabled form on clean installs without saving provider credentials.
                form.doc.enable_semantic_search = 1;
                await form.trigger("refresh");
            }
            const group = '.inner-group-button[data-label="' + encodeURIComponent(win.__("Maintenance")) + '"]';
            const action = '.dropdown-item[data-label="' + encodeURIComponent(win.__("Rebuild Dinext Document Index")) + '"]';
            return { group, action };
        }).then(({ group, action }) => {
            cy.get(group + ' > button[data-toggle="dropdown"]:visible').should("have.length", 1).click();
            cy.get(group + " " + action + ":visible").should("have.length", 1).click();
        });
        cy.wait("@queueIndex").its("request.method").should("equal", "POST");
    });
});
