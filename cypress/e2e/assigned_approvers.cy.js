import {
	impersonateDeskUser, loginDeskSession, searchDeskDocuments,
	selectDeskLink, selectUploadFiles, uploadModal, visitDesk,
	prepareReviewRequest,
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
const editEndpoint = "**/api/method/dinext_dms.console.edit_document";
const cardReadEndpoint = "**/api/method/dinext_dms.console.open_document*";
const voteEndpoint = "**/api/method/dinext_common.workflow_approval.api.vote";
const voteStatusEndpoint = "**/api/method/dinext_common.workflow_approval.api.get_vote_status*";
const editFeedback = sidebar + " [data-dms-edit-feedback]";
const workflowError = sidebar + " [data-dms-workflow-error]";
const voteError = ".modal:visible [data-dms-vote-error]";
const workflowComments = sidebar + " [data-dms-workflow-comments]";
const noteTab = sidebar + ' [role="tab"][data-fieldname="tab_notes"]';
const titleInput = sidebar + ' input[data-fieldname="title"]';
const descriptionInput = editorField("description") + " .ql-editor[contenteditable=true]";
const commentInput = ".modal:visible [data-fieldname='comment'] textarea";
const requestValue = (body, key) => typeof body === "string" ? new URLSearchParams(body).get(key) : body[key];

const fixture = () => Cypress.env("dmsAssignedApprovers");
const button = action => cy.get(sidebar + ' button[data-action="' + action + '"]');
const vote = label => cy.get(voteButtons + '[aria-label="' + label + '"]');
const card = ({ title }) => cy.contains(".paperless-card", title);

function openDocument({ document, revision }, name = revision) {
	visitDesk(consolePath + "?" + new URLSearchParams({ document, revision: name }));
	cy.get(picker).should("have.value", name);
}

function searchDocument(case_) {
	searchDeskDocuments(case_.title);
	return card(case_).should("be.visible");
}

function openAssignment(case_, user, revision = case_.revision) {
	if (user) {
		loginDeskSession(user);
		visitDesk(consolePath);
	}
	searchDocument(case_).find(".doc-action-marker").should("be.visible").click({ scrollBehavior: "center" });
	cy.get(picker).should("have.value", revision);
}

function switchToGroupApprover(data, case_) {
	loginDeskSession(data.readers.unselected);
	visitDesk(consolePath);
	searchDocument(case_).find(".doc-action-marker").should("not.exist");
	card(case_).click();
	cy.get(picker).should("have.value", case_.effective);
	cy.get(voteButtons).should("not.exist");
	impersonateDeskUser({
		actor: data.impersonator, email: data.readers.group, label: data.delegatorLabel,
		reason: "Synthetic DMS approval delegation",
	});
	visitDesk(consolePath);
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
	prepareReviewRequest();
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


function checkSingleCompletedVote(case_, approver, requestId, taskName) {
	cy.request({
		url: "/api/resource/Workflow Task",
		qs: {
			fields: JSON.stringify(["name", "status", "correlation_id", "performed_by"]),
			filters: JSON.stringify({ reference_doctype: "Dinext Document Revision", reference_name: case_.revision,
				workflow_state: "Pending Approval", approver }),
		},
	}).its("body.data").should("deep.equal", [
		{ name: taskName, status: "Completed", correlation_id: requestId, performed_by: approver },
	]);
}

function startDirectVote(case_, data) {
	loginDeskSession(data.editor);
	openDocument(case_);
	sendForReview(assignedWorkflow);
	openAssignment(case_, data.readers.direct);
}

const suite = fixture() ? describe : describe.skip;
suite("Assigned approvers for managed Document revisions", () => {
	beforeEach(() => {
		cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("saveDraft");
		cy.intercept("POST", "**/api/method/dinext_dms.api.request_review").as("sendForReview");
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("vote");
	});


	for (const [width, theme] of [[1440, "light"], [390, "dark"]]) {
		it("keeps edits across tabs after a conflict on " + width + "px " + theme + " Desk", () => {
			const { editor, cases } = fixture();
			const case_ = cases.feedback;
			cy.viewport(width, 900);
			loginDeskSession(editor);
			openDocument(case_);
			cy.document().then(doc => doc.documentElement.setAttribute("data-theme", theme));
			button("edit").click();
			cy.get(noteTab).click();
			cy.get(descriptionInput).clear().type("Unsaved synthetic description");
			cy.get(detailsTab).click();
			cy.get(titleInput).clear().blur();
			button("save-edit").click();
			cy.focused().should("have.attr", "data-fieldname", "title");
			cy.contains(sidebar, "Fill in Title").should("be.visible");
			cy.get(titleInput).type("Unsaved synthetic title").blur();

			cy.intercept("POST", editEndpoint, {
				statusCode: 409, body: { exc_type: "TimestampMismatchError" },
			}).as("conflict");
			button("save-edit").click();
			cy.wait("@conflict");
			cy.get(editFeedback).should("be.visible").and("contain.text", "document changed");
			cy.get(titleInput).should("have.value", "Unsaved synthetic title");
			cy.get(noteTab).click();
			cy.get(descriptionInput).should("have.text", "Unsaved synthetic description");
			button("save-edit").should("be.disabled");
			button("reload-edit").click();
			cy.contains(".modal:visible button", /^No$/).click();
			cy.get(descriptionInput).should("have.text", "Unsaved synthetic description");
			button("reload-edit").click();
			cy.contains(".modal:visible button", /^Yes$/).click();
			cy.get(picker).should("have.value", case_.revision);
			button("edit").should("be.enabled");
			button("save-edit").should("not.exist");
		});
	}

	it("checks the document before retrying a save with a lost response", () => {
		const { editor, cases } = fixture();
		loginDeskSession(editor);
		openDocument(cases.feedback);
		button("edit").click();
		cy.get(noteTab).click();
		cy.get(descriptionInput).clear().type("Synthetic save after verification");
		cy.intercept("GET", cardReadEndpoint).as("verifySave");
		cy.intercept({ method: "GET", url: cardReadEndpoint, times: 1 }, {
			statusCode: 503, body: {},
		}).as("failedSaveCheck");
		cy.intercept({ method: "POST", url: editEndpoint, times: 1 }, { statusCode: 504, body: {} }).as("lostSave");
		button("save-edit").click();
		cy.wait("@lostSave").then(({ request }) => {
			cy.wrap(requestValue(request.body, "operation_id")).as("operation");
		});
		cy.wait("@failedSaveCheck");
		cy.get(editFeedback).should("be.visible");
		button("save-edit").should("be.disabled");
		cy.get(descriptionInput).should("have.text", "Synthetic save after verification");
		button("check-edit").click();
		cy.wait("@verifySave").its("response.statusCode").should("eq", 200);
		button("save-edit").should("be.enabled").click();
		cy.wait("@saveDraft").then(({ request, response }) => {
			expect(response.statusCode).to.equal(200);
			cy.get("@operation").should("eq", requestValue(request.body, "operation_id"));
		});
		button("edit").should("be.visible");
		cy.get(noteTab).click();
		cy.contains(editorField("description"), "Synthetic save after verification").should("be.visible");
	});

	it("assigns one vote to each selected user and waits for all before scheduling release", () => {
		const data = fixture();
		const case_ = data.cases.approve;
		loginDeskSession(data.editor);
		openDocument(case_);
		cy.get(approversTab).should("be.visible").then(tab => expect(tab.text().trim()).to.equal("Workflow"));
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

		loginDeskSession(data.readers.direct);
		const actionsEndpoint = "**/api/method/dinext_dms.console.get_revision_actions*";
		cy.intercept("GET", actionsEndpoint).as("workflowActions");
		cy.intercept({ method: "GET", url: actionsEndpoint, query: { revision: case_.revision }, times: 1 }, {
			statusCode: 503, body: {},
		}).as("unavailableActions");
		openDocument(case_);
		cy.wait("@unavailableActions");
		button("retry-workflow-actions").should("be.visible").click();
		cy.wait("@workflowActions").its("response.statusCode").should("eq", 200);

		const remark = "Synthetic revision needs corrections";
		const apply = () => cy.contains(".modal:visible button", /^Apply$/);
		const openReject = () => {
			vote(reject).click();
			apply().should("be.disabled");
			cy.get(commentInput).type(remark).blur();
		};
		openReject();
		cy.intercept({ method: "POST", url: voteEndpoint, times: 1 }, {
			statusCode: 417, body: { exc_type: "WorkflowApprovalConflictError" },
		}).as("staleVote");
		apply().click();
		cy.wait("@staleVote");
		cy.get(voteError).should("be.visible").and("contain.text", "task is no longer available");
		cy.get(commentInput).should("have.value", remark).and("have.attr", "readonly");
		cy.get(".modal:visible button.btn-primary").should("not.be.visible");
		cy.get(".modal:visible .btn-modal-close").click();

		openReject();
		cy.intercept("GET", voteStatusEndpoint).as("verifyVote");
		cy.intercept({ method: "GET", url: voteStatusEndpoint, times: 1 }, {
			statusCode: 503, body: {},
		}).as("failedVoteCheck");
		cy.intercept({ method: "POST", url: voteEndpoint, times: 1 }, { statusCode: 504, body: {} }).as("lostVote");
		apply().click();
		cy.wait("@lostVote").then(({ request }) => {
			cy.wrap(requestValue(request.body, "request_id")).as("voteOperation");
		});
		cy.wait("@failedVoteCheck");
		cy.get(voteError).should("be.visible");
		cy.get(commentInput).should("have.value", remark);
		cy.get(".modal:visible .btn-modal-close").click();
		vote(approve).click();
		cy.wait("@verifyVote").its("response.body.message.status").should("eq", "Working");
		cy.get(workflowError).should("be.visible").and("contain.text", "You can retry");
		cy.get("@vote.all").should("have.length", 0);
		openReject();
		apply().click();
		cy.wait("@vote").then(({ request, response }) => {
			expect(response.statusCode).to.equal(200);
			expect(response.body.message.transitioned).to.equal(true);
			cy.get("@voteOperation").should("eq", requestValue(request.body, "request_id"));
		});
		cy.get(commentInput).should("not.exist");
		visitDesk(consolePath);
		searchDocument(case_).find(".doc-action-marker").should("not.exist");

		loginDeskSession(data.editor);
		openDocument(case_);
		cy.get(selectedRevision).should("contain.text", "Rejected");
		button("review").should("not.exist");
		inspectRevision(case_.revision, { workflow_state: "Rejected", approval_outcome: "Rejected" });
		cy.get(workflowComments).should("be.visible").and("contain.text", remark);
		cy.get(workflowComments).invoke("text").should("match", /DMS Assignment Direct/i);
		cy.viewport(390, 900);
		cy.reload();
		cy.document().then(doc => doc.documentElement.setAttribute("data-theme", "dark"));
		cy.get(workflowComments).should("be.visible").and("contain.text", remark);
		cy.viewport(1440, 900);

		loginDeskSession(data.readers.unselected);
		openDocument(case_, case_.effective);
		cy.get(workflowComments).should("not.exist");
		cy.request({
			url: "/api/method/dinext_common.workflow_approval.api.get_workflow_comments?" + new URLSearchParams({
				doctype: "Dinext Document Revision", name: case_.revision,
			}),
			failOnStatusCode: false,
		}).its("status").should("eq", 403);
		loginDeskSession(data.editor);
		openDocument(case_);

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
			cy.get(workflowComments).should("not.exist");
			cy.get(picker).select(case_.revision);
			cy.get(workflowComments).should("be.visible").and("contain.text", remark);
			cy.get(picker).select(newRevision);
			cy.get(workflowComments).should("not.exist");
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

		prepareReviewRequest();
		button("submit").should("not.exist");
		button("review").click();
		cy.wait("@sendForReview").then(({ request, response }) => {
			expect(requestedWorkflow(request)).to.equal(assignedWorkflow);
			expect(response.statusCode).to.equal(417);
			expect(response.body._server_messages).to.contain(message);
		});
		cy.get(workflowError).should("be.visible").and("contain.text", message);
		cy.get(".modal:visible").should("not.exist");
		cy.get(selectedRevision).should("contain.text", "Draft");
		inspectRevision(case_.revision, { workflow_state: "Draft", docstatus: 0, review_requested: 1 });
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
		vote(reject).click();
		cy.get(commentInput).should("not.exist");
		assertVote(true);
		loginDeskSession(data.editor);
		openDocument(case_);
		cy.get(selectedRevision).should("contain.text", "Rejected");
		cy.get(workflowComments).should("not.exist");
	});

	it("recovers a lost response after the server records the vote once", () => {
		const data = fixture();
		const case_ = data.cases.lostVoteResponse;
		startDirectVote(case_, data);
		const requests = [];
		cy.intercept({ method: "POST", url: voteEndpoint, middleware: true }, req => {
			requests.push(requestValue(req.body, "request_id"));
		});
		cy.intercept("GET", voteStatusEndpoint).as("committedVoteStatus");
		cy.intercept({ method: "POST", url: voteEndpoint, times: 1 }, req => {
			req.continue(res => {
				expect(res.statusCode, res.body._server_messages).to.equal(200);
				expect(res.body.message).to.include({ status: "Completed", transitioned: true });
				res.send({ statusCode: 504, body: {} });
			});
		}).as("lostCommittedResponse");

		vote(approve).click();
		cy.wait("@lostCommittedResponse").then(({ request }) => {
			const id = requestValue(request.body, "request_id");
			const task = requestValue(request.body, "task_name");
			expect(id).to.be.a("string").and.not.be.empty;
			cy.wait("@committedVoteStatus").then(({ request: check, response }) => {
				expect(check.query.task_name).to.equal(task);
				expect(response.body.message).to.include({ status: "Completed", transitioned: true });
			});
			cy.get(voteButtons).should("not.exist");
			cy.get(workflowError).should("contain.text", "task is no longer available");
			checkSingleCompletedVote(case_, data.readers.direct, id, task);
			cy.then(() => expect(requests).to.deep.equal([id]));
		});
	});

	it("checks the same task again after a lost status response before retrying the vote", () => {
		const data = fixture();
		const case_ = data.cases.lostStatusResponse;
		startDirectVote(case_, data);
		const requests = [];
		cy.intercept({ method: "POST", url: voteEndpoint, middleware: true }, req => {
			requests.push(requestValue(req.body, "request_id"));
		});
		cy.intercept("GET", voteStatusEndpoint).as("recoveredStatus");
		cy.intercept({ method: "GET", url: voteStatusEndpoint, times: 1 }, req => {
			req.continue(res => {
				expect(res.statusCode).to.equal(200);
				expect(res.body.message).to.include({ status: "Working", round_status: "Open" });
				res.send({ statusCode: 504, body: {} });
			});
		}).as("lostStatusResponse");
		// The first vote never reaches the server, so the real assignment stays open.
		cy.intercept({ method: "POST", url: voteEndpoint, times: 1 }, {
			statusCode: 504, body: {},
		}).as("unconfirmedVote");

		vote(approve).click();
		cy.wait("@unconfirmedVote").then(({ request }) => {
			const id = requestValue(request.body, "request_id");
			const task = requestValue(request.body, "task_name");
			expect(id).to.be.a("string").and.not.be.empty;
			cy.wait("@lostStatusResponse").its("request.query.task_name").should("eq", task);
			cy.get(workflowError).should("contain.text", "Check the task again before retrying");
			vote(approve).click();
			cy.wait("@recoveredStatus").then(({ request: check, response }) => {
				expect(check.query.task_name).to.equal(task);
				expect(response.body.message).to.include({ status: "Working", round_status: "Open" });
			});
			cy.get(workflowError).should("contain.text", "You can retry");
			cy.then(() => expect(requests).to.deep.equal([id]));
			vote(approve).click();
			cy.wait("@vote").then(({ request: retry, response }) => {
				expect(requestValue(retry.body, "request_id")).to.equal(id);
				expect(response.body.message).to.include({ status: "Completed", transitioned: true });
			});
			cy.get(voteButtons).should("not.exist");
			checkSingleCompletedVote(case_, data.readers.direct, id, task);
			cy.then(() => expect(requests).to.deep.equal([id, id]));
		});
	});

	it("checks a task that closed while the approval buttons were on screen", () => {
		const { editor, cases, readers, fallbackWorkflow } = fixture();
		const case_ = cases.closed;
		loginDeskSession(editor);
		openDocument(case_);
		sendForReview(fallbackWorkflow);

		loginDeskSession(readers.legacy);
		cy.intercept({ method: "GET", url: "**/api/method/dinext_dms.console.get_revision_actions*",
			query: { revision: case_.revision } }).as("ownTask");
		openDocument(case_);
		cy.wait("@ownTask").then(({ response }) => {
			const action = response.body.message.find(item => item.decision === "reject");
			expect(action?.task_name).to.be.a("string");
			cy.window({ log: false }).then(win => cy.request({
				method: "POST", url: "/api/method/dinext_common.workflow_approval.api.vote",
				body: { task_name: action.task_name, transition_uuid: action.transition_uuid, request_id: win.crypto.randomUUID() },
				headers: { "X-Frappe-CSRF-Token": win.frappe.csrf_token }, log: false,
			})).its("body.message.status").should("eq", "Completed");
		});
		cy.intercept("GET", voteStatusEndpoint).as("closedVoteStatus");
		cy.intercept({ method: "POST", url: voteEndpoint, times: 1 }, { statusCode: 504, body: {} }).as("lostClosedVote");
		vote(approve).click();
		cy.wait("@lostClosedVote");
		cy.wait("@closedVoteStatus").its("response.body.message.status").should("eq", "Completed");
		cy.get(workflowError).should("be.visible").and("contain.text", "task is no longer available");
		cy.get(voteButtons).should("not.exist");
	});

	it("hides the approvers and keeps standard Submit for a disabled category", () => {
		const data = fixture();
		const case_ = data.cases.disabled;
		loginDeskSession(data.editor);
		openDocument(case_);
		cy.get(approversTab).should("be.visible").click();
		cy.get(editorField(fields.users)).should("not.exist");
		button("review").should("not.exist");
		button("edit").click();
		cy.get(approversTab).should("be.visible").click();
		cy.get(editorField(fields.users)).should("not.exist");
		button("cancel-edit").click();
		cy.intercept("POST", "**/api/method/dinext_dms.api.submit_revision").as("submitRevision");
		button("submit").click();
		cy.wait("@submitRevision").its("response.statusCode").should("eq", 200);
		cy.get(selectedRevision).should("contain.text", "Effective Revision");
		inspectRevision(case_.revision, { docstatus: 1, publication_status: "Effective" });
	});
});
