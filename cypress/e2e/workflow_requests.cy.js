import { loginDeskSession, readyDeskDialog, selectDeskLink, visitDesk } from "../support/desk";

const sidebar = ".managed-sidebar";
const tab = sidebar + ' [role="tab"][data-fieldname="custom_dinext_approvers_tab"]';
const section = sidebar + ' .form-section[data-fieldname="custom_dinext_approvers_section"]';
const field = name => sidebar + ' .frappe-control[data-fieldname="' + name + '"]';
const checkbox = name => cy.get(field(name)).find('input[data-fieldname="' + name + '"][type="checkbox"]');
const button = name => cy.get(sidebar + ' button[data-action="' + name + '"]');
const fixture = () => Cypress.env("dmsWorkflowRequests");

function open(doc, user = fixture().editor) {
	loginDeskSession(user);
	visitDesk("/app/document-management-console?" + new URLSearchParams({
		document: doc.document, revision: doc.revision,
	}));
	cy.get("#dms-console-revision").should("have.value", doc.revision);
	cy.get(tab).should($tab => expect($tab.text().trim()).to.equal("Workflow")).click();
}

function saveRequest(fieldname) {
	cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("saveRequest");
	checkbox(fieldname).check();
	button("save-edit").click();
	cy.wait("@saveRequest").its("response.statusCode").should("eq", 200);
	button("edit").should("be.visible");
}

function openHelp(revision) {
	cy.intercept("GET", "**/api/method/dinext_common.workflow_approval.diagram.get_workflow_diagram*").as("diagram");
	button("workflow-help").should("be.visible").click();
	cy.wait("@diagram").then(({request, response}) => {
		expect(new URL(request.url).searchParams.get("name")).to.equal(revision);
		expect(response.statusCode).to.equal(200);
		expect(response.body.message.routes).to.have.length(1);
	});
	cy.get(".dinext-workflow-diagram-dialog:visible .dinext-diagram-node").should("exist");
	readyDeskDialog(".dinext-workflow-diagram-dialog:visible").find(".btn-modal-close").click();
	cy.get(".dinext-workflow-diagram-dialog:visible").should("not.exist");
}

function finishAsReviewer(doc, label, state) {
	open(doc, fixture().reviewer);
	cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("finishWorkflow");
	cy.get(sidebar + ' button[data-action^="vote-"][aria-label="' + label + '"]').click();
	cy.wait("@finishWorkflow").its("response.statusCode").should("eq", 200);
	cy.get("#dms-console-revision option:checked").should("contain.text", state);
}

describe("Workflow requests on the selected DMS revision", () => {
	it("prepares role approval separately and uses the configured action and required comment", () => {
		const { role } = fixture();
		open(role);
		cy.get(section + ":visible").should("not.exist");
		button("workflow-help").should("not.exist");
		button("edit").click();
		checkbox("review_requested").check();
		button("cancel-edit").click();
		button("workflow-help").should("not.exist");
		cy.get(tab).click();
		button("edit").click();
		checkbox("review_requested").should("not.be.checked");
		saveRequest("review_requested");
		openHelp(role.revision);
		cy.intercept("POST", "**/api/method/dinext_dms.api.request_review").as("firstReview");
		button("review").should("have.attr", "aria-label", role.action).click();
		cy.get(".modal:visible [data-fieldname='comment'] textarea").should("be.visible")
			.type("Synthetic comment for the configured first transition");
		cy.contains(".modal:visible button", /^Apply$/).click();
		cy.wait("@firstReview").its("response.statusCode").should("eq", 200);
		cy.get("#dms-console-revision option:checked").should("contain.text", "Pending Approval");
		finishAsReviewer(role, "Approve", "Effective Revision");
	});

	it("uses the category rule and prepares selected-approver approval in one save", () => {
		const { assigned, reviewer } = fixture();
		open(assigned);
		cy.window().its("frappe").then(frappe => {
			const metadata = frappe.get_meta("Document").fields.find(field => field.fieldname === "custom_dinext_approvers_section");
			expect(metadata.depends_on).to.equal("eval:doc.__dinext_approver_selection_enabled");
		});
		cy.get(section).should("be.visible");
		button("edit").click();
		selectDeskLink(field("custom_dinext_approval_users"), reviewer);
		saveRequest("review_requested");
		openHelp(assigned.revision);
		cy.intercept("POST", "**/api/method/dinext_dms.api.request_review").as("startAssigned");
		button("review").click();
		cy.wait("@startAssigned").then(({request, response}) => {
			const data = typeof request.body === "string" ? Object.fromEntries(new URLSearchParams(request.body)) : request.body;
			expect(data.expected_workflow).to.equal("Dinext Document Revision Assigned Approvers");
			expect(response.statusCode).to.equal(200);
		});
		cy.get("#dms-console-revision option:checked").should("contain.text", "Pending Approval");
		finishAsReviewer(assigned, "Approve", "Effective Revision");
	});

	it("saves both dates and prepares acknowledgment on the same submitted revision", () => {
		const { acknowledgment, reader } = fixture();
		const dates = { expiry_date: "2032-03-08", review_date: "2032-02-15" };
		open(acknowledgment, reader);
		cy.get(sidebar + ' button[data-action="edit"]').should("not.exist");
		cy.get(sidebar + ' button[data-action="workflow-help"]').should("not.exist");
		open(acknowledgment);
		button("edit").click();
		cy.get(field("review_requested")).should("be.visible").find("input:enabled:visible").should("not.exist");
		cy.get(sidebar + ' [role="tab"][data-fieldname="tab_details"]').click();
		cy.window().then(win => {
			for (const [name, value] of Object.entries(dates)) {
				const displayed = win.frappe.datetime.str_to_user(value, false, true);
				cy.get(field(name)).find("input").should("be.enabled").type("{selectall}" + displayed).blur();
			}
		});
		cy.get(tab).click();
		saveRequest("ack_requested");
		cy.get("#dms-console-revision").should("have.value", acknowledgment.revision).find("option").should("have.length", 1);
		cy.request({ url: "/api/method/dinext_dms.console.get_revision_fields", qs: acknowledgment })
			.its("body.message.values").should("include", { ...dates, ack_requested: 1 });
		openHelp(acknowledgment.revision);
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("startAcknowledgment");
		cy.get(sidebar + ' button[data-action^="vote-"][aria-label="Request Document Acknowledgment"]').click();
		cy.wait("@startAcknowledgment").its("response.statusCode").should("eq", 200);
		cy.get("#dms-console-revision option:checked").should("contain.text", "Pending Acknowledgment");
		finishAsReviewer(acknowledgment, "Acknowledge Document Revision", "Acknowledgment Completed");
	});

	it("serializes starting a prepared review and clearing its request", () => {
		const { race } = fixture();
		open(race);
		button("edit").click();
		saveRequest("review_requested");
		const url = "/api/method/dinext_dms.console.get_revision_fields";
		const qs = { document: race.document, revision: race.revision };
		cy.request({ url, qs }).its("body.message.stamp").then(stamp => {
			cy.window().then(win => {
				const command = (method, args) => win.frappe.call({ method, args, type: "POST", silent: true });
				return Promise.allSettled([
					command("dinext_dms.console.edit_document", {
						...qs, changes: { review_requested: 0 }, expected: stamp,
					}),
					command("dinext_dms.api.request_review", {
						revision: race.revision, operation_id: "race-" + Date.now(), comment: "Synthetic concurrent start",
					}),
				]);
			}).then(([clear, start]) => {
				expect([clear, start].filter(result => result.status === "fulfilled")).to.have.length(1);
				cy.request({ url, qs }).its("body.message").then(fields => {
					expect(Boolean(fields.values.review_requested)).to.equal(start.status === "fulfilled");
					expect(fields.editable.includes("review_requested")).to.equal(clear.status === "fulfilled");
				});
			});
		});
	});
});
