import {
	expandDesktopSearch, loginDeskSession, selectDeskLink, selectUploadFiles, visitDesk,
} from "../support/desk";

const consolePath = "/app/document-management-console";
const sidebar = ".managed-sidebar";
const picker = "#dms-console-revision";
const selectedRevision = picker + " option:checked";
const approversTab = sidebar + ' [role="tab"][data-fieldname="custom_dinext_approvers_tab"]';
const detailsTab = sidebar + ' [role="tab"][data-fieldname="tab_details"]';
const editorField = field => sidebar + ' [data-fieldname="' + field + '"]';
const dateField = "custom_dinext_effective_date";
const fields = {
	users: "custom_dinext_approval_users",
	groups: "custom_dinext_approval_groups",
	departments: "custom_dinext_approval_departments",
};
const assignedWorkflow = "Dinext Document Revision Assigned Approvers";
const voteButtons = sidebar + ' button[data-action^="vote-"]';
const approve = "Approve";
const reject = "Reject";
const fixture = () => Cypress.env("dmsAssignedApprovers");
const button = action => cy.get(sidebar + ' button[data-action="' + action + '"]');
const vote = label => cy.get(voteButtons + '[aria-label="' + label + '"]');
const card = ({ title }) => cy.contains(".paperless-card", title);

function openDocument({ document, revision }, name = revision) {
	visitDesk(consolePath + "?" + new URLSearchParams({ document, revision: name }));
	cy.get(picker).should("have.value", name);
}

function findDocument(case_) {
	visitDesk(consolePath);
	expandDesktopSearch();
	cy.get(".paperless-toolbar .search-box input").clear().type(case_.title);
	return card(case_).should("be.visible");
}

function openAssignment(case_, user, revision = case_.revision) {
	if (user) loginDeskSession(user);
	findDocument(case_).find(".doc-action-marker").should("be.visible").click();
	cy.get(picker).should("have.value", revision);
}

function switchToGroupApprover(data) {
	loginDeskSession(data.readers.unselected);
	visitDesk(consolePath);
	cy.intercept("POST", "**/api/method/frappe.core.doctype.user.user.impersonate").as("switchUser");
	cy.get(".delegation-menu button[data-toggle='dropdown']").click();
	cy.contains(".delegation-menu .dropdown-item", data.delegatorLabel).click();
	cy.get(".modal:visible [data-fieldname='reason'] textarea").type("Synthetic DMS approval delegation");
	cy.contains(".modal:visible button", /^Continue$/).click();
	cy.wait("@switchUser").its("response.statusCode").should("eq", 200);
	cy.window().should(win => {
		expect(win.frappe?.session?.user).to.equal(data.readers.group);
		expect(win.frappe?.boot?.user?.impersonated_by).to.equal(data.readers.unselected);
	});
}

function chooseApprover(field, value) {
	const control = editorField(field);
	cy.get(control).find(".table-multiselect").should("be.visible");
	selectDeskLink(control, value);
	cy.get(control).find('.tb-selected-value[data-value="' + encodeURIComponent(value) + '"]')
		.should("be.visible");
}

function saveDraft() {
	button("save-edit").click();
	cy.wait("@saveDraft").its("response.statusCode").should("eq", 200);
	button("edit").should("be.visible");
}

function sendForReview(workflow) {
	button("review").should("have.attr", "aria-label", "Request Document Review").click();
	cy.wait("@sendForReview").then(({ request, response }) => {
		expect(response.statusCode, response.body._server_messages || response.body.exception).to.equal(200);
		const selected = typeof request.body === "string"
			? new URLSearchParams(request.body).get("expected_workflow")
			: request.body.expected_workflow;
		expect(selected).to.equal(workflow);
	});
	cy.get(selectedRevision).should("contain.text", "Pending Approval");
}

function inspectRevision(name, expected) {
	cy.request({
		url: "/api/resource/" + encodeURIComponent("Dinext Document Revision") + "/" + encodeURIComponent(name),
		log: false,
	}).its("body.data").should("include", expected);
}

function assertVote(transitioned) {
	cy.wait("@vote").then(({ response }) => {
		expect(response.statusCode, response.body._server_messages || response.body.exception).to.equal(200);
		expect(response.body.message.transitioned).to.equal(transitioned);
	});
}

const suite = fixture() ? describe : describe.skip;
suite("Assigned approvers for managed Document revisions", () => {
	beforeEach(() => {
		cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("saveDraft");
		cy.intercept("POST", "**/api/method/dinext_dms.api.request_review").as("sendForReview");
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("vote");
	});

	it("assigns one vote to each selected user and waits for all before scheduling release", () => {
		const data = fixture();
		const case_ = data.cases.approve;
		loginDeskSession(data.editor);
		openDocument(case_);
		cy.get(approversTab).should("be.visible").then(tab => expect(tab.text().trim()).to.equal("Approvers"));
		button("edit").click();
		cy.get(approversTab).click();
		chooseApprover(fields.users, data.readers.direct);
		chooseApprover(fields.groups, data.group);
		chooseApprover(fields.departments, data.department);
		cy.get(detailsTab).click();
		cy.window().then(win => {
			const formatted = win.frappe.datetime.str_to_user(data.effectiveDate);
			const input = editorField(dateField) + " input, " + sidebar + ' input[data-fieldname="' + dateField + '"]';
			cy.get(input).filter(":visible").should("have.length", 1).clear().type(formatted).blur();
		});
		saveDraft();
		openDocument(case_);
		cy.get(approversTab).should("be.visible");
		sendForReview(assignedWorkflow);

		loginDeskSession(data.readers.unselected);
		findDocument(case_).find(".doc-action-marker").should("not.exist");
		openDocument(case_, case_.effective);
		cy.get(voteButtons).should("not.exist");

		openAssignment(case_, data.readers.direct);
		vote(approve).click();
		assertVote(false);
		findDocument(case_).find(".doc-action-marker").should("not.exist");

		switchToGroupApprover(data);
		openAssignment(case_);
		vote(approve).click();
		assertVote(false);
		cy.task("verifyAssignedApproverVote", null, { log: false, timeout: 80000 });
		findDocument(case_).find(".doc-action-marker").should("not.exist");

		openAssignment(case_, data.readers.department);
		vote(approve).click();
		assertVote(true);
		findDocument(case_).find(".doc-action-marker").should("not.exist");

		loginDeskSession(data.editor);
		openDocument(case_);
		cy.get(selectedRevision).should("contain.text", "Awaiting Effective Date");
		cy.get(picker + " option").filter((_, option) => option.value === case_.effective)
			.should("contain.text", "Effective Revision");
		inspectRevision(case_.revision, {
			docstatus: 0,
			approval_outcome: "Approved",
			publication_status: "Awaiting Effective Date",
			effective_date: data.effectiveDate,
		});
	});

	it("requires a rejection comment and carries the selection to an editable new revision", () => {
		const data = fixture();
		const case_ = data.cases.reject;
		loginDeskSession(data.editor);
		openDocument(case_);
		button("edit").click();
		cy.get(approversTab).click();
		chooseApprover(fields.users, data.readers.direct);
		saveDraft();
		sendForReview(assignedWorkflow);

		openAssignment(case_, data.readers.direct);
		vote(reject).click();
		cy.contains(".modal:visible button", /^Apply$/).should("be.disabled");
		cy.get(".modal:visible [data-fieldname='comment'] textarea").type("Synthetic revision needs corrections").blur();
		cy.contains(".modal:visible button", /^Apply$/).click();
		assertVote(true);
		findDocument(case_).find(".doc-action-marker").should("not.exist");

		loginDeskSession(data.editor);
		openDocument(case_);
		cy.get(selectedRevision).should("contain.text", "Rejected");
		button("review").should("not.exist");
		inspectRevision(case_.revision, { workflow_state: "Rejected", approval_outcome: "Rejected" });
		cy.intercept("POST", "**/api/method/dinext_dms.api.ingest").as("newRevision");
		button("new-revision").click();
		selectUploadFiles({
			contents: Cypress.Buffer.from(case_.title + " corrected"),
			fileName: "assigned-approvers-corrected.txt",
		});
		cy.wait("@newRevision").then(({ response }) => {
			expect(response.statusCode, response.body._server_messages || response.body.exception).to.equal(200);
			const newRevision = response.body.message.name;
			expect(newRevision).not.to.equal(case_.revision);
			cy.get(picker).should("have.value", newRevision);
			button("edit").click();
			cy.get(approversTab).click();
			const users = editorField(fields.users);
			cy.get(users).find('.tb-selected-value[data-value="' + encodeURIComponent(data.readers.direct) + '"]')
				.should("be.visible");
			chooseApprover(fields.users, data.readers.group);
			saveDraft();
			sendForReview(assignedWorkflow);
			openAssignment(case_, data.readers.group, newRevision);
			inspectRevision(newRevision, { workflow_state: "Pending Approval" });
		});
	});

	it("uses the matching role workflow when the assigned roster is empty", () => {
		const data = fixture();
		const case_ = data.cases.empty;
		loginDeskSession(data.editor);
		openDocument(case_);
		sendForReview(data.fallbackWorkflow);
		openAssignment(case_, data.readers.legacy);
		vote(approve).should("be.visible");
	});

	it("hides the tab and keeps standard Submit for a disabled category", () => {
		const data = fixture();
		const case_ = data.cases.disabled;
		loginDeskSession(data.editor);
		openDocument(case_);
		cy.get(approversTab).should("not.exist");
		button("review").should("not.exist");
		button("edit").click();
		cy.get(approversTab).should("not.exist");
		button("cancel-edit").click();
		cy.intercept("POST", "**/api/method/dinext_dms.api.submit_revision").as("submitRevision");
		button("submit").click();
		cy.wait("@submitRevision").its("response.statusCode").should("eq", 200);
		cy.get(selectedRevision).should("contain.text", "Effective Revision");
		inspectRevision(case_.revision, { docstatus: 1, publication_status: "Effective" });
	});
});
