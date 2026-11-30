import { loginDeskSession, visitDesk } from "../support/desk";
import { consoleUrl, editor, picker } from "../support/document_form";

const sidebar = ".managed-sidebar";
const status = sidebar + ' [data-fieldname="status"] .indicator-pill';
const details = sidebar + ' [role="tab"][data-fieldname="tab_details"]';
const action = (key) => sidebar + ' [data-action="' + key + '"]';
const exitFixture = () => Cypress.env("dmsRevisionExit");

function open(document, revision) {
	visitDesk(consoleUrl(document, revision));
	if (revision) cy.get(picker).should("have.value", revision);
}

function checkWithdrawn({ document, effective, revision }) {
	cy.request("/api/resource/Dinext%20Document%20Revision/" + encodeURIComponent(revision))
		.its("body.data").should("include", { workflow_state: "Withdrawn", docstatus: 0 });
	cy.request({ url: "/api/method/dinext_dms.console.get_document", qs: { document } })
		.its("body.message").should(({ history, working, effective: current }) => {
			expect(working).to.equal(null);
			expect(current.name).to.equal(effective);
			expect(history.map(({name}) => name)).to.have.members([effective, revision]);
		});

	open(document, revision);
	cy.get(details).click();
	cy.get(status).should("contain.text", "Withdrawn");
	cy.get(action("edit")).should("not.exist");
	cy.get(action("discard")).should("not.exist");
}

function checkColor(label, color) {
	for (const theme of ["light", "dark"]) {
		cy.window().then(win => win.frappe.ui.set_theme(theme));
		cy.get("html").should("have.attr", "data-theme", theme);
		cy.get(status).should("be.visible").and("contain.text", label).and("have.class", color)
			.should(($pill) => {
				const pill = $pill[0];
				const doc = pill.ownerDocument;
				const control = doc.createElement("span");
				control.className = "indicator-pill " + color;
				doc.body.append(control);
				const style = doc.defaultView.getComputedStyle(control);
				const background = style.backgroundColor;
				const foreground = style.color;
				control.remove();
				expect(background).not.to.equal("rgba(0, 0, 0, 0)");
				expect($pill.css("background-color")).to.equal(background);
				expect($pill.css("color")).to.equal(foreground);
			});
	}
}

describe("DMS sidebar revision exit and states", () => {
	it("withdraws through the configured Workflow and preserves the effective revision", () => {
		const { withdrawal, withdrawAction } = exitFixture();
		loginDeskSession(editor);
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("vote");
		open(withdrawal.document, withdrawal.revision);
		cy.get(sidebar + ' [data-action^="vote-"][aria-label="' + withdrawAction + '"]').click();
		cy.wait("@vote").its("response.statusCode").should("eq", 200);
		checkWithdrawn(withdrawal);
	});

	it("discards from the labeled button after Submit and keeps the draft in history", () => {
		const { discard } = exitFixture();
		loginDeskSession(editor);
		cy.viewport(1440, 900);
		cy.intercept("POST", "**/api/method/dinext_dms.api.discard_draft").as("discard");
		open(discard.document, discard.revision);
		cy.get(sidebar + ' .dms-sidebar-workflow [data-action="submit"]').should("be.visible")
			.next('[data-action="discard"]').should("be.visible").and("contain.text", "Discard Draft")
			.find("i.fa-trash").should("be.visible");
		cy.get(action("discard")).click();
		cy.contains(".modal.show", "Discard this working revision?").contains("button", /^Yes$/).click();
		cy.wait("@discard").its("response.statusCode").should("eq", 200);
		checkWithdrawn(discard);
	});

	it("shows configured Document States colors on managed and standalone cards in both themes", () => {
		loginDeskSession("Administrator");
		cy.intercept({
			method: "GET", pathname: "/api/method/frappe.desk.form.load.getdoctype", query: { doctype: "Document" },
		}, (request) => {
			delete request.query.cached_timestamp;
			request.continue((response) => {
				const meta = response.body.docs.find(doc => doc.name === "Document");
				const overrides = { Draft: "Light Blue", Submitted: "Purple", Registered: "Purple" };
				for (const state of meta.states) {
					if (overrides[state.title]) state.color = overrides[state.title];
				}
			});
		}).as("documentMeta");

		const { discard: { document, effective }, standalone } = exitFixture();
		open(document, effective);
		cy.wait("@documentMeta").its("response.statusCode").should("eq", 200);
		cy.get(details).click();
		cy.get(picker + " option:checked").then(($option) => {
			checkColor($option.text().includes("Registered") ? "Registered" : "Submitted", "purple");
		});

		open(standalone);
		cy.get(details).click();
		checkColor("Draft", "light-blue");
	});
});
