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
    it("places Semantic Search between the query and chat and switches the search mode", () => {
        const toolbar = ".paperless-toolbar";
        const input = ".search-box input";
        const semantic = "[data-dms-tool='semantic']";
        const chat = "[data-dms-tool='chat']";
        const query = "synthetic corridor inspection";
        const emptyPage = { body: { message: { items: [], next: null } } };

        function checkRow() {
            cy.get(toolbar).find(chat).should("be.visible");
            cy.get(toolbar).find(semantic).should("have.length", 1).and("be.visible");
            cy.get(toolbar).should(($toolbar) => {
                const [field, semanticButton, chatButton] = [input, semantic, chat].map((selector) =>
                    $toolbar[0].querySelector(selector).getBoundingClientRect()
                );
                const centerY = ({ top, height }) => top + height / 2;
                expect(semanticButton.left, "button follows the field").to.be.at.least(field.right);
                expect(chatButton.left, "chat follows semantic search").to.be.at.least(semanticButton.right);
                expect(centerY(semanticButton)).to.be.closeTo(centerY(field), 1);
                expect(centerY(chatButton)).to.be.closeTo(centerY(field), 1);
            });
        }

        function checkQuery(requestAlias) {
            cy.wait(requestAlias).its("request.query.filters").should((filters) => {
                expect(JSON.parse(filters).query).to.equal(query);
            });
        }

        loginDeskSession("Administrator");
        cy.viewport(1440, 900);
        cy.intercept("GET", "**/api/method/dinext_dms.console.options*", (request) => {
            request.continue((response) => {
                response.body.message.semantic_available = true;
                response.body.message.chat_available = true;
            });
        });
        cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*", emptyPage).as("textDocuments");
        cy.intercept("GET", "**/api/method/dinext_dms.console.semantic_documents*", emptyPage).as("semanticDocuments");
        visitDesk("/app/document-management-console?" + new URLSearchParams({ query }));
        checkQuery("@textDocuments");

        cy.window().then((win) => win.frappe.ui.set_theme("light"));
        cy.get("html").should("have.attr", "data-theme", "light");
        checkRow();
        cy.get(toolbar).find(semantic).should("have.attr", "aria-pressed", "false");

        cy.viewport(320, 844);
        cy.window().then((win) => win.frappe.ui.set_theme("dark"));
        cy.get("html").should("have.attr", "data-theme", "dark");
        cy.get(toolbar + " .dms-search-toggle").click();
        cy.get(toolbar).should("have.attr", "data-dms-search-open", "false");
        cy.get(toolbar).should("not.have.attr", "data-dms-search-animating");
        checkRow();

        cy.get(toolbar).find(semantic).click().should("have.attr", "aria-pressed", "true");
        checkQuery("@semanticDocuments");
        cy.get(toolbar).find(semantic).click().should("have.attr", "aria-pressed", "false");
        checkQuery("@textDocuments");
        cy.get(toolbar).find(input).should("have.value", query);
    });
});
