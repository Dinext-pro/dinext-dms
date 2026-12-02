import { expandDesktopSearch, login, loginDeskSession, visitDesk } from "../support/desk";

const consolePath = "/app/document-management-console";
const sidebar = ".managed-sidebar";
const picker = "#dms-console-revision";
const selected = picker + " option:checked";
const details = sidebar + ' [role="tab"][data-fieldname="tab_details"]';
const notification = ".dropdown-notifications .notifications-icon:visible";
const status = sidebar + ' [data-fieldname="status"] .indicator-pill';
const dateField = sidebar + ' [data-fieldname="custom_dinext_effective_date"]';
const voteButtons = sidebar + ' button[data-action^="vote-"]';
const button = (action) => cy.get(sidebar + ' button[data-action="' + action + '"]');
const vote = (label) => cy.get(voteButtons + '[aria-label="' + label + '"]');
const card = (case_) => cy.contains(".paperless-card", case_.title);
const fixture = () => Cypress.env("dmsScheduledRelease");

function open(case_, revision = case_.revision) {
	visitDesk(consolePath + "?" + new URLSearchParams({ document: case_.document, revision }));
	cy.get(picker).should("have.value", revision);
}

function selectFromMarker(case_) {
	visitDesk(consolePath);
	expandDesktopSearch();
	cy.get(".paperless-toolbar .search-box input").clear().type(case_.title);
	card(case_).find(".doc-action-marker").should("be.visible").click();
	cy.get(picker).should("have.value", case_.revision);
}

function option(revision) {
	return cy.get(picker + " option").filter((_, row) => row.value === revision);
}

function checkProjection(flow, position, state) {
	cy.task("verifyReleaseProjection", { flow, position, state }, { log: false, timeout: 80000 });
}

function inspectRevision(revision, expected) {
	cy.request({
		url: "/api/resource/" + encodeURIComponent("Dinext Document Revision") + "/" + encodeURIComponent(revision),
		log: false,
	}).its("body.data").should("include", expected);
}

function setDateAndStartReview(case_, date, start, legalState) {
	visitDesk("/app/document/" + case_.document + "?" + new URLSearchParams({ revision: case_.revision }));
	cy.location("pathname").should("eq", consolePath);
	cy.get(picker).should("have.value", case_.revision);
	button("edit").click();
	cy.get(details).click();
	cy.window().then((win) => {
		const formatted = win.frappe.datetime.str_to_user(date);
		const input = dateField + " input, " + sidebar + ' input[data-fieldname="custom_dinext_effective_date"]';
		cy.get(input).filter(":visible").should("have.length", 1).clear().type(formatted).blur();
		cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("saveDate");
		button("save-edit").click();
		cy.wait("@saveDate").its("response.statusCode").should("eq", 200);
		cy.get(details).click();
		cy.get(dateField).should("contain.text", formatted);
	});
	cy.intercept("POST", "**/api/method/dinext_dms.api.request_review").as("startReview");
	button("review").should("contain.text", start).click();
	cy.wait("@startReview").its("response.statusCode").should("eq", 200);
	cy.get(selected).should("contain.text", legalState);
}

function checkReturnedToEffective(case_) {
	cy.get(picker).should("have.value", case_.effective);
	cy.contains(".alert[role='status']", "Document is unavailable.").should("not.exist");
	card(case_).find(".doc-action-marker").should("not.exist");
}

function confirmLegal(case_, data) {
	loginDeskSession(data.reviewers.legal.email);
	selectFromMarker(case_);
	vote(data.actions.legal).click();
	cy.contains(".modal:visible button", /^Apply$/).should("be.disabled");
	cy.get(".modal:visible [data-fieldname='comment'] textarea").type("Synthetic legal review complete").blur();
	cy.contains(".modal:visible button", /^Apply$/).click();
	cy.wait("@vote").then(({ response }) => {
		expect(response.statusCode).to.equal(200);
		expect(response.body.message.transitioned).to.equal(true);
	});
	checkReturnedToEffective(case_);
}

function impersonate({ email, label }) {
	login("Administrator");
	visitDesk("/app/dinext");
	cy.intercept("POST", "**/api/method/frappe.core.doctype.user.user.impersonate").as("switchUser");
	cy.get(".delegation-menu button[data-toggle='dropdown']").click();
	cy.contains(".delegation-menu .dropdown-item", label).click();
	cy.get(".modal:visible [data-fieldname='reason'] textarea").type("Synthetic DMS release acceptance");
	cy.contains(".modal:visible button", /^(Continue|\u041f\u0440\u043e\u0434\u043e\u043b\u0436\u0438\u0442\u044c)$/).click();
	cy.wait("@switchUser").its("response.statusCode").should("eq", 200);
	cy.window().should((win) => expect(win.frappe?.session?.user).to.equal(email));
	cy.get(notification).first().click();
	cy.contains(".dropdown-notifications .panel-notifications:visible .notification-item", "Synthetic DMS release acceptance")
		.should("be.visible");
}

function checkWaitingAsEditor(case_, data, flow) {
	loginDeskSession(data.editor);
	open(case_);
	cy.get(details).click();
	cy.get(status).should("be.visible").and("have.text", "Awaiting Effective Date");
	cy.window().then((win) => cy.get(dateField).should("contain.text", win.frappe.datetime.str_to_user(data.date)));
	option(case_.effective).should("contain.text", "Effective Revision");
	button("discard").should("be.visible").and("have.attr", "aria-label", "Discard");
	button("review").should("not.exist");
	button("submit").should("not.exist");
	button("new-revision").should("not.exist");
	cy.request({
		url: "/api/method/dinext_dms.console.get_revision_fields",
		qs: { document: case_.document, revision: case_.revision },
		log: false,
	}).its("body.message.editable").should("not.include", "custom_dinext_effective_date");
	inspectRevision(case_.revision, {
		docstatus: 0,
		workflow_state: data.states[flow],
		approval_outcome: "Approved",
		effective_date: data.date,
		publication_status: "Awaiting Effective Date",
	});
}

function configureWorkflow(data) {
	loginDeskSession("Administrator");
	const resource = "/api/resource/Workflow/" + encodeURIComponent(data.name);
	let opened;
	cy.request({ url: resource, log: false }).its("body.data").then((doc) => { opened = doc; });
	visitDesk("/app/workflow/" + encodeURIComponent(data.name));
	const rowForm = ".grid-row-open .form-in-grid";
	const openRow = (table, label) =>
		cy.contains('[data-fieldname="' + table + '"] .grid-row', label).find(".btn-open-row").click();
	for (const outcome of [data.states.release, data.states.discard]) {
		openRow("states", outcome);
		cy.get(rowForm + ' select[data-fieldname="update_field"]')
			.should("have.value", "approval_outcome").find('option[value="approval_outcome"]').should("exist");
		cy.get(rowForm + ' select[data-fieldname="doc_status"]').should("have.value", "0");
		cy.get(rowForm + ' input[data-fieldname="update_value"]').should("have.value", "Approved");
		cy.get(rowForm + " .grid-collapse-row").click();
	}

	openRow("transitions", data.actions.legal);
	const commentRequired = rowForm + ' input[data-fieldname="custom_comment_is_required"]:visible';
	cy.get(commentRequired).should("have.length", 1).and("not.be.checked");
	cy.get(commentRequired).check();
	cy.get(commentRequired).should("be.checked");
	cy.get(rowForm + " .grid-collapse-row").click();

	cy.intercept("POST", "**/api/method/frappe.desk.form.save.savedocs*").as("saveWorkflow");
	cy.window().should((win) => {
		const form = win.cur_frm;
		expect(form.doc.name).to.equal(data.name);
		expect(form.is_dirty()).to.equal(true);
		const step = form.doc.transitions.find(({ action }) => action === data.actions.legal);
		expect(Number(step.custom_comment_is_required)).to.equal(1);
	});
	cy.window().then((win) => {
		const form = win.cur_frm;
		// Preserve the complete form record when Desk has omitted fields. Use the
		// version originally opened so the server can still detect concurrent updates.
		const complete = (row, original) => {
			for (const [field, value] of Object.entries(original)) {
				if (row[field] === undefined) row[field] = value;
			}
		};
		complete(form.doc, opened);
		for (const table of ["states", "transitions"]) {
			const originals = new Map(opened[table].map((row) => [row.name, row]));
			for (const row of form.doc[table]) complete(row, originals.get(row.name));
		}
		expect(form.doc.modified).to.equal(opened.modified);
		expect(form.doc.creation).to.equal(opened.creation);
	});
	cy.get(".page-head:visible .primary-action").should("be.enabled").click();
	// The directly submitted v1s are outside this approval route. Confirm Frappe's standard warning.
	cy.window().then((win) => cy.contains(".modal:visible button", win.__("Save Anyway")).click());
	cy.wait("@saveWorkflow", { requestTimeout: 45000 }).then(({ response }) => {
		expect(response.statusCode, response.body._server_messages || response.body.exception).to.equal(200);
	});
	cy.request({ url: resource, log: false }).its("body.data").should((saved) => {
		for (const field of ["workflow_name", "custom_selection_order", "custom_activation_condition", "is_active"]) {
			expect(saved[field]).to.equal(opened[field]);
		}
		expect(saved.transitions.find(({ action }) => action === data.actions.legal).custom_comment_is_required).to.equal(1);
	});
}

const releaseSuite = fixture() ? describe : describe.skip;
releaseSuite("Configurable approval and effective date on managed Document editions", () => {
	before(() => configureWorkflow(fixture()));

	beforeEach(() => {
		expect(fixture(), "scheduled release fixture").to.be.an("object");
		cy.intercept("POST", "**/api/method/dinext_common.workflow_approval.api.vote").as("vote");
	});

	for (const flow of ["release", "discard"]) {
		it(flow === "release" ? "publishes a due edition and preserves visible superseded history"
			: "discards a second positive outcome while its effective date is pending", () => {
			const data = fixture();
			const case_ = data.cases[flow];
			loginDeskSession(data.editor);
			setDateAndStartReview(case_, data.date, data.actions.start, data.states.legal);
			checkProjection(flow, "legal", "open");
			confirmLegal(case_, data);
			checkProjection(flow, "legal", "closed");
			checkProjection(flow, "director", "open");

			loginDeskSession(data.reviewers.director.email);
			selectFromMarker(case_);
			cy.get(selected).should("contain.text", data.states.director);
			const labels = ($buttons) => [...$buttons].map((item) => item.getAttribute("aria-label")).sort();
			let directActions;
			cy.get(voteButtons).should("have.length", 2).then(($buttons) => {
				directActions = labels($buttons);
				expect(directActions).to.deep.equal([data.actions.release, data.actions.discard].sort());
			});
			if (flow === "release") {
				impersonate(data.reviewers.director);
				selectFromMarker(case_);
				cy.get(voteButtons).should(($buttons) => expect(labels($buttons)).to.deep.equal(directActions));
			}

			vote(data.actions[flow]).click();
			cy.wait("@vote").then(({ response }) => {
				expect(response.statusCode).to.equal(200);
				expect(response.body.message.transitioned).to.equal(true);
			});
			checkReturnedToEffective(case_);
			checkProjection(flow, "director", "closed");
			if (flow === "release") {
				cy.window().then((win) => cy.request({
					method: "POST", url: "/api/method/logout", log: false,
					headers: { "X-Frappe-CSRF-Token": win.frappe.csrf_token },
				}));
			}
			checkWaitingAsEditor(case_, data, flow);

			if (flow === "discard") {
				cy.intercept("POST", "**/api/method/dinext_dms.api.discard_draft").as("discard");
				button("discard").click();
				cy.contains(".modal:visible button", /^Yes$/).click();
				cy.wait("@discard").its("response.statusCode").should("eq", 200);
				open(case_);
				cy.get(selected).should("contain.text", "Withdrawn");
				option(case_.effective).should("contain.text", "Effective Revision");
				button("discard").should("not.exist");
				inspectRevision(case_.revision, {
					docstatus: 0,
					approval_outcome: "Approved",
					effective_date: data.date,
					publication_status: "Withdrawn",
				});
				return;
			}

			cy.task("activateSyntheticRelease", null, { log: false, timeout: 80000 });
			open(case_);
			cy.get(selected).should("contain.text", "Effective Revision");
			option(case_.effective).should("contain.text", "Superseded");
			inspectRevision(case_.revision, { docstatus: 1, publication_status: "Effective" });
			cy.get(picker).select(case_.effective);
			cy.get(details).click();
			cy.get(status).should("be.visible").and("have.text", "Superseded");
			button("discard").should("not.exist");
			button("edit").should("not.exist");
			inspectRevision(case_.effective, {
				docstatus: 2, publication_status: "Superseded", superseded_by: case_.revision,
			});
		});
	}
});
