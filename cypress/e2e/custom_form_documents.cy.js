import { loginDeskSession, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";

describe("Related documents on a custom form", () => {
    it("opens the exact filtered catalog from an installed custom type", () => {
        const target = Cypress.env("dmsCustomTarget");
        expect(target, "seed_custom_form_target output").to.be.an("object");
        loginDeskSession("Administrator");
        const slug = target.doctype.toLowerCase().replaceAll(" ", "-");
        visitDesk("/app/" + slug + "/" + encodeURIComponent(target.name));
        cy.window().should(win => {
            expect(win.cur_frm?.docname).to.eq(target.name);
        }).then(win => new Cypress.Promise(resolve => win.frappe.after_ajax(resolve)));
        cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*").as("customRelatedDocuments");
        cy.window().then(win => {
            const group = '.page-head:visible .inner-group-button[data-label="' + encodeURIComponent(win.__("View")) + '"]';
            const action = '.dropdown-item[data-label="' + encodeURIComponent(win.__("Documents")) + '"]';
            cy.get(group + " > button:visible").should("have.length", 1).click();
            cy.get(group + " " + action + ":visible").should("have.length", 1).click();
        });
        cy.location("pathname").should("eq", consolePath);
        cy.location("search").should(search => {
            const params = new URLSearchParams(search);
            expect(params.get("target_doctype")).to.eq(target.doctype);
            expect(params.get("target_name")).to.eq(target.name);
        });
        cy.get(".paperless-toolbar:visible").should("have.length", 1);
        cy.wait("@customRelatedDocuments", { requestTimeout: Cypress.config("defaultCommandTimeout") }).then(({ response }) => {
            expect(response.statusCode).to.eq(200);
            expect(response.body.message.items.map(item => item.document)).to.deep.eq([target.document]);
        });
        cy.get(".doc-title").should("have.length", 1);
    });
});
