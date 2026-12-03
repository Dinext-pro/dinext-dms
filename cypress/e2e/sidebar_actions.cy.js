import { login, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const footer = ".managed-sidebar .sidebar-footer";
const reviewer = Cypress.env("dmsApprovalReviewer") || "localhost-dms-reviewer1@example.test";
const voteButtons = "button[data-action^='vote-']";

function openRevision(document) {
	login(reviewer);
	visitDesk(consolePath + "?" + new URLSearchParams({ document }));
	cy.get("#dms-console-revision").contains("option", "Working Revision").invoke("val").then((name) => {
		cy.get("#dms-console-revision").select(name);
	});
}

describe("Document sidebar workflow actions", () => {
	it("shows styled workflow buttons and the reviewer’s document tools on the right in both themes", () => {
		openRevision(Cypress.env("dmsSidebarApprove"));
		cy.get(footer).find(voteButtons).should("have.length", 2);
		for (const theme of ["light", "dark"]) {
			cy.window().then((win) => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			cy.get(footer).then(($footer) => {
				const win = $footer[0].ownerDocument.defaultView;
				const style = win.frappe.dinext.workflowTransitionStyle;
				for (const [label, state] of [["Approve", "Approved"], ["Reject", "Rejected"]]) {
					cy.wrap($footer).find(`${voteButtons}[aria-label="${label}"]`)
						.should(($button) => expect($button.text().trim()).to.equal(label))
						.find(".dinext-workflow-transition")
						.should("have.attr", "data-workflow-style", style({ next_state: state }));
				}
			});
			cy.get(footer).find(".dms-sidebar-utilities").should(($tools) => {
				const buttons = [...$tools.find("button, a")];
				expect(buttons.map((item) => item.getAttribute("aria-label"))).to.deep.equal([
					"Chat with Documents", "Copy Link", "Export ZIP", "Download Original File",
				]);
				expect(buttons.every((item) => !item.textContent.trim())).to.equal(true);
				const bounds = buttons.at(-1).getBoundingClientRect();
				const right = $tools.closest(footer)[0].getBoundingClientRect().right;
				expect(right - bounds.right).to.be.within(0, 20);
			});
		}
	});

	it("keeps every document action in the right group for an editor", () => {
		login(Cypress.env("dmsSidebarEditor") || "localhost-dms-editor@example.test");
		visitDesk(consolePath + "?" + new URLSearchParams({ document: Cypress.env("dmsSidebarEditable") }));
		cy.get("#dms-console-revision option:checked").should("contain.text", "Effective Revision");
		cy.get(footer).should(($footer) => {
			const actions = $footer.find("button, a").not(".dms-sidebar-workflow button, .dms-sidebar-workflow a");
			const utilities = [...$footer.find(".dms-sidebar-utilities button, .dms-sidebar-utilities a")];
			expect(utilities.map((item) => item.getAttribute("aria-label"))).to.include.members([
				"New Revision", "Edit", "Edit Tags", "Add Reference",
				"Chat with Documents", "Copy Link", "Export ZIP", "Download Original File",
			]);
			expect(utilities).to.have.length(actions.length);
			const right = $footer[0].getBoundingClientRect().right;
			expect(right - utilities.at(-1).getBoundingClientRect().right).to.be.within(0, 20);
		});
		cy.get(footer).find('button[data-action="edit-tags"]').click();
		cy.get('.modal.show .multiselect-list[data-fieldname="tags"] > [data-toggle="dropdown"]')
			.should(($trigger) => {
				const trigger = $trigger[0];
				const area = trigger.closest(".control-input");
				expect(trigger.clientWidth, "usable width of the tag selector").to.be.at.least(area.clientWidth - 2);
				expect(trigger.textContent.trim(), "selection or empty-state prompt").to.not.equal("");
			});
	});

	it("shows the icons configured for the workflow actions in buttons and in the menu", () => {
		for (const [fixture, menu] of [["dmsSidebarApprove", false], ["dmsSidebarMultiple", true]]) {
			openRevision(Cypress.env(fixture));
			if (menu) cy.get(footer).contains("button", "Workflow").click();
			for (const [label, action] of [["Approve", "Approve Document Revision"], ["Reject", "Reject Document Revision"]]) {
				cy.get(footer).find(`${voteButtons}[aria-label="${label}"]`).should(($button) => {
					const doc = $button[0].ownerDocument;
					const { frappe } = doc.defaultView;
					expect(frappe.boot.workflow_action_icons[action]).to.be.a("string").and.not.be.empty;
					const expected = doc.createElement("div");
					expected.innerHTML = frappe.dinext.workflowTransitionLabel({ action }, label);
					const iconHref = (element) => element?.getAttribute("href") || element?.getAttribute("xlink:href");
					const href = iconHref(expected.querySelector("use"));
					expect(href).to.be.a("string").and.not.be.empty;
					expect(iconHref($button.find("use")[0])).to.equal(href);
				});
			}
		}
	});

	it("puts every transition in a single menu when there are three choices", () => {
		openRevision(Cypress.env("dmsSidebarMultiple"));
		const menu = () => cy.get(footer).contains("button", "Workflow");
		menu().should("have.attr", "aria-expanded", "false");
		cy.get(footer).find(`${voteButtons}:visible`).should("not.exist");
		menu().click().should("have.attr", "aria-expanded", "true");
		cy.get(footer).find(`.dropdown-menu ${voteButtons}`).should(($actions) => {
			expect([...$actions].map((item) => item.getAttribute("aria-label"))).to.have.members([
				"Approve", "Reject", "DMS Escalate Review",
			]);
		});
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("voteFromMenu");
		const escalate = () => cy.get(footer).find(`${voteButtons}[aria-label="DMS Escalate Review"]`);
		escalate().find(".dinext-workflow-transition").should("have.attr", "data-workflow-style", "warning");
		escalate().click();
		cy.wait("@voteFromMenu").its("response.statusCode").should("eq", 200);
		cy.get("#dms-console-revision option:checked").should("contain.text", "DMS Escalated Review");
	});
});
