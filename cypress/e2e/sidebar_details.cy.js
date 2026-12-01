import { loginDeskSession, selectRelatedFilterRecord, visitDesk } from "../support/desk";

const sidebar = ".managed-sidebar";
const tools = sidebar + " .sidebar-footer";
const blocks = sidebar + " .dms-sidebar-details";
const records = blocks + " .dms-sidebar-relations";
const tags = blocks + " .dms-sidebar-tags";
const detailsTab = sidebar + ' [role="tab"][data-fieldname="tab_details"]';
const drawerButton = (action) => tools + ' [data-action="' + action + '"]';

function openCard(user, document, revision) {
	loginDeskSession(user);
	visitDesk("/app/document-management-console?" + new URLSearchParams({ document, ...(revision ? { revision } : {}) }));
	cy.get(detailsTab).should("be.visible");
}

function showDetails() {
	cy.get(detailsTab).click();
	cy.get(blocks).should(($blocks) => {
		const panel = $blocks.closest('[role="tabpanel"]')[0];
		expect(panel.id).to.match(/-tab_details$/);
		const controls = [...panel.querySelectorAll(".frappe-control:not(.hide-control)")];
		expect(controls.at(-1)).to.equal($blocks.closest(".frappe-control")[0]);
	});
	cy.get(records).should("be.visible");
	cy.get(tags).should("be.visible");
}

function toggleTag(tag) {
	cy.get(drawerButton("edit-tags")).click();
	cy.get('.modal.show .multiselect-list > [data-toggle="dropdown"]').click();
	cy.contains(".modal.show .selectable-item", tag).click();
	cy.get(".modal.show .modal-header").click();
	cy.contains(".modal.show .modal-footer button", /^Save$/).click();
	cy.get(".modal.show").should("not.exist");
}

function addAndRemoveTask(task) {
	cy.get(drawerButton("reference")).click();
	selectRelatedFilterRecord("Task", task);
	cy.contains(".modal.show button.btn-primary", /^Add Reference$/).click();
	cy.contains(records + " a", task).should("be.visible");
	cy.get(records).find('[data-action="unlink-reference"]').should("not.exist");

	cy.get(drawerButton("reference")).click();
	cy.contains(".modal.show .dms-reference-entry", task)
		.find('[data-action="unlink-reference"]').click();
	cy.contains(".modal.show button", /^Yes$/).click();
	cy.contains(records + " a", task).should("not.exist");
	cy.get(".modal.show").should("not.exist");
}

describe("Related records and tags in the document sidebar", () => {
	it("keeps the blocks at the end of Details and orders the managed footer", () => {
		const { document, revision } = Cypress.env("dmsNativeTools").share;
		const { tag } = Cypress.env("dmsDocumentForm");
		const { task } = Cypress.env("dmsContext");
		openCard("Administrator", document, revision);
		cy.get(tools + " .dms-sidebar-utilities").should(($toolbar) => {
			const order = [...$toolbar.find("[data-action]")].map(node => node.dataset.action);
			expect(order[order.indexOf("edit-tags") + 1], "action after Edit Tags").to.equal("reference");
			expect(order.slice(-4), "actions at the right edge").to.deep.equal([
				"external-links", "archive-export", "download", "trash",
			]);
		});
		cy.viewport(390, 844);
		cy.get(tools + " .dms-sidebar-edge-actions").should(($group) => {
			const buttons = [...$group.find("[data-action]")].map(node => node.getBoundingClientRect());
			expect(buttons).to.have.length(4);
			expect(new Set(buttons.map(box => box.top)).size).to.equal(1);
			expect(buttons.map(box => box.left)).to.deep.equal(buttons.map(box => box.left).sort((a, b) => a - b));
		});
		cy.viewport(1440, 900);
		cy.window().should((win) => {
			const section = win.frappe.get_meta("Document").fields.find(df => df.fieldname === "sb_party");
			expect(Number(section.hidden), "Party and Tags is hidden in Document metadata").to.equal(1);
		});
		cy.get(blocks).should("not.be.visible");
		for (const theme of ["light", "dark"]) {
			cy.window().then(win => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			showDetails();
			cy.get(sidebar + ' [role="tab"][data-fieldname="dms_preview"]').click();
			cy.get(blocks).should("not.be.visible");
		}
		showDetails();
		cy.get(tags).should("not.contain.text", tag);
		toggleTag(tag);
		cy.get(tags).should("contain.text", tag);
		toggleTag(tag);
		cy.get(tags).should("not.contain.text", tag);
		addAndRemoveTask(task);
		cy.get("#dms-console-revision").should("have.value", revision);
	});

	it("edits standalone Document tags and correspondent through the same footer controls", () => {
		const standalone = Cypress.env("dmsSidebarStandalone");
		const { tag } = Cypress.env("dmsDocumentForm");
		const { task } = Cypress.env("dmsContext");
		openCard("Administrator", standalone);
		showDetails();
		cy.get(records).find("a").should("not.exist");
		cy.get(tags).should("not.contain.text", tag);
		toggleTag(tag);
		cy.get(tags).should("contain.text", tag);
		toggleTag(tag);
		cy.get(tags).should("not.contain.text", tag);
		addAndRemoveTask(task);
		cy.location("search").should((search) => {
			expect(new URLSearchParams(search).get("document")).to.equal(standalone);
		});
	});

	it("shows Details to a reader with no footer editing actions", () => {
		const { document, v1 } = Cypress.env("dmsDocumentForm");
		openCard("dms-reader@example.test", document, v1);
		showDetails();
		cy.get(drawerButton("edit-tags")).should("not.exist");
		cy.get(drawerButton("reference")).should("not.exist");
	});

	it("shows the styled start action or Submit on the left for the selected draft", () => {
		const { review, direct } = Cypress.env("dmsSidebarLifecycle");
		for (const [fixture, action, label, state] of [
			[review, "review", "Request Review", "Pending Approval"],
			[direct, "submit", "Submit", "Submitted"],
		]) {
			openCard("Administrator", fixture.document, fixture.revision);
			cy.get(tools + ' .dms-sidebar-workflow [data-action="' + action + '"]')
				.should(($button) => {
					expect($button).to.be.visible;
					expect($button.attr("aria-label")).to.equal(label);
					expect($button.text()).to.contain(label);
					const win = $button[0].ownerDocument.defaultView;
					const transition = $button.find(".dinext-workflow-transition");
					expect(transition.attr("data-workflow-style"))
						.to.equal(win.frappe.dinext.workflowTransitionStyle({ next_state: state }));
					expect(transition.find("svg, i")).to.have.length(1);
					const group = $button.closest(".dms-sidebar-workflow")[0].getBoundingClientRect();
					const utilities = $button.closest(".sidebar-footer")
						.find(".dms-sidebar-utilities")[0].getBoundingClientRect();
					expect(group.left).to.be.lessThan(utilities.left);
				});
			cy.get(drawerButton(action === "review" ? "submit" : "review")).should("not.exist");
		}
	});
});
