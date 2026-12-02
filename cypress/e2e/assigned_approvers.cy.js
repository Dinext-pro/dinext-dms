import {
	expandDesktopSearch, loginDeskSession, selectDeskLink, selectUploadFiles, uploadModal, visitDesk,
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

function searchDocument(case_) {
	expandDesktopSearch();
	cy.get(".paperless-toolbar .search-box input").clear().type(case_.title);
	return card(case_).should("be.visible");
}

function openAssignment(case_, user, revision = case_.revision) {
	if (user) {
		loginDeskSession(user);
		visitDesk(consolePath);
	}
	searchDocument(case_).find(".doc-action-marker").should("be.visible").click();
	cy.get(picker).should("have.value", revision);
}

function switchToGroupApprover(data, case_) {
	loginDeskSession(data.readers.unselected);
	visitDesk(consolePath);
	searchDocument(case_).find(".doc-action-marker").should("not.exist");
	card(case_).click();
	cy.get(picker).should("have.value", case_.effective);
	cy.get(voteButtons).should("not.exist");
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

function approverPill(field, value) {
	return cy.get(editorField(field)).find('.tb-selected-value[data-value="' + encodeURIComponent(value) + '"]');
}

function chooseApprover(field, value) {
	const control = editorField(field);
	cy.get(control).find(".table-multiselect").should("be.visible");
	selectDeskLink(control, value);
	approverPill(field, value).should("be.visible");
	cy.get(control).find("input").blur();
	cy.get(control).find("input").should("have.attr", "aria-expanded", "false");
}

function removeApprover(field, value) {
	approverPill(field, value).find(".btn-remove").click();
	approverPill(field, value).should("not.exist");
	cy.get(editorField(field)).find("input").should("have.attr", "aria-expanded", "false");
}

function saveDraft() {
	button("save-edit").click();
	cy.wait("@saveDraft").its("response.statusCode").should("eq", 200);
	button("edit").should("be.visible");
}

function requestedWorkflow({ body }) {
	return typeof body === "string" ? new URLSearchParams(body).get("expected_workflow") : body.expected_workflow;
}

function sendForReview(workflow) {
	button("review").should("have.attr", "aria-label", "Request Document Review").click();
	cy.wait("@sendForReview").then(({ request, response }) => {
		expect(response.statusCode, response.body._server_messages || response.body.exception).to.equal(200);
		expect(requestedWorkflow(request)).to.equal(workflow);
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
		const selections = [
			[fields.users, data.readers.direct, data.readers.unselected],
			[fields.groups, data.group, data.removedGroup],
			[fields.departments, data.department, data.removedDepartment],
		];
		for (const [field, selected, removed] of selections) {
			chooseApprover(field, selected);
			chooseApprover(field, removed);
			removeApprover(field, removed);
		}
		cy.get(detailsTab).click();
		cy.window().then(win => {
			const formatted = win.frappe.datetime.str_to_user(data.effectiveDate);
			const input = editorField(dateField) + " input, " + sidebar + ' input[data-fieldname="' + dateField + '"]';
			cy.get(input).filter(":visible").should("have.length", 1).clear().type(formatted).blur();
		});
		saveDraft();
		button("edit").click();
		cy.get(approversTab).click();
		for (const [field, selected, removed] of selections) {
			approverPill(field, selected).should("be.visible");
			approverPill(field, removed).should("not.exist");
		}
		button("cancel-edit").click();
		sendForReview(assignedWorkflow);

		openAssignment(case_, data.readers.direct);
		vote(approve).click();
		assertVote(false);
		card(case_).find(".doc-action-marker").should("not.exist");

		switchToGroupApprover(data, case_);
		openAssignment(case_);
		vote(approve).click();
		assertVote(false);
		cy.task("verifyAssignedApproverVote", null, { log: false, timeout: 80000 });
		card(case_).find(".doc-action-marker").should("not.exist");

		openAssignment(case_, data.readers.department);
		vote(approve).click();
		assertVote(true);
		card(case_).find(".doc-action-marker").should("not.exist");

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
		visitDesk(consolePath);
		searchDocument(case_).find(".doc-action-marker").should("not.exist");

		loginDeskSession(data.editor);
		openDocument(case_);
		cy.get(selectedRevision).should("contain.text", "Rejected");
		button("review").should("not.exist");
		inspectRevision(case_.revision, { workflow_state: "Rejected", approval_outcome: "Rejected" });
		cy.intercept("POST", "**/api/method/dinext_dms.api.ingest").as("newRevision");
		button("new-revision").should("be.visible").and("be.enabled").click();
		cy.window().should(win => {
			const dialog = win.cur_dialog;
			const title = dialog?.display ? dialog.$wrapper.find(".modal-title").text().trim() : "no open dialog";
			expect(dialog?.$wrapper.is(uploadModal), "Upload dialog after New Revision (" + title + ")").to.equal(true);
		});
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
			approverPill(fields.users, data.readers.direct).should("be.visible");
			removeApprover(fields.users, data.readers.direct);
			chooseApprover(fields.users, data.readers.group);
			saveDraft();
			sendForReview(assignedWorkflow);
			openAssignment(case_, data.readers.group, newRevision);
			inspectRevision(newRevision, { workflow_state: "Pending Approval" });
			vote(approve).click();
			assertVote(true);
			cy.get(selectedRevision).should("contain.text", "Effective Revision");
		});
	});

	it("keeps the revision editable when the selected approver lacks document access", () => {
		const data = fixture();
		const case_ = data.cases.inaccessible;
		const message = "No eligible approvers can advance this workflow.";
		loginDeskSession(data.editor);
		openDocument(case_);
		button("edit").click();
		cy.get(approversTab).click();
		chooseApprover(fields.users, data.inaccessibleUser);
		saveDraft();

		button("submit").should("not.exist");
		button("review").click();
		cy.wait("@sendForReview").then(({ request, response }) => {
			expect(requestedWorkflow(request)).to.equal(assignedWorkflow);
			expect(response.statusCode).to.equal(417);
			expect(response.body._server_messages).to.contain(message);
		});
		cy.contains(".modal:visible .modal-body", message).should("be.visible")
			.closest(".modal").find(".btn-modal-close").click();
		cy.get(selectedRevision).should("contain.text", "Draft");
		inspectRevision(case_.revision, { workflow_state: "Draft", docstatus: 0, review_requested: 0 });
		button("edit").click();
		cy.get(approversTab).click();
		approverPill(fields.users, data.inaccessibleUser).should("be.visible");
		button("save-edit").should("be.visible").and("be.enabled");
		button("cancel-edit").click();
		cy.task("verifyNoReviewTasks", null, { log: false, timeout: 80000 });

		loginDeskSession(data.readers.legacy);
		visitDesk(consolePath);
		searchDocument(case_).find(".doc-action-marker").should("not.exist");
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
