const author = Cypress.env("dmsActor") || "dms-editor@example.test";

// Capture command names for failed tests. Arguments can contain private form and session data.
const traceOperations = new Set(["request", "visit", "session", "get", "contains", "click", "type", "wait", "intercept", "task", "should"]);
const commandTrace = [];
Cypress.on("test:before:run", () => { commandTrace.length = 0; });
Cypress.on("command:start", (command) => {
	const operation = command.attributes?.name;
	if (!traceOperations.has(operation)) return;
	commandTrace.push(operation);
	if (commandTrace.length > 20) commandTrace.shift();
});
Cypress.on("fail", (error) => {
	if (commandTrace.length) error.message += "\nDMS commands: " + commandTrace.join(" > ");
	throw error;
});

Cypress.on("uncaught:exception", (error) => {
	// Chromium can defer a resize notification while Desk switches layouts.
	if (error.message.includes("ResizeObserver loop completed with undelivered notifications")) return false;
});

export function login(user = author) {
	cy.clearAllCookies();
	const sid = Cypress.env("dmsSessions")?.[user];
	if (sid) {
		cy.setCookie("sid", sid, { log: false });
		return;
	}
	cy.request({
		method: "POST", url: "/api/method/login", log: false,
		body: { usr: user, pwd: Cypress.env("dmsPassword") },
	});
}

export function loginDeskSession(user) {
	cy.session(["dms-desk-user", user], () => login(user), {
		validate() {
			cy.request({ url: "/api/method/frappe.auth.get_logged_user", log: false })
				.its("body.message").should("eq", user);
		},
	});
}

export function visitDesk(path) {
	const controls = ["replies", "timeline", "comment"];
	cy.visit(path);
	cy.window().should((win) => {
		if (win.document.querySelector('script[src*="/assets/frappe_comment_xt/js/frappe_comment_xt.js"]')) {
			const executed = win.frappe?.assets?._executed || [];
			for (const name of controls) {
				expect(executed, `loaded ${name} control`).to.include(`/assets/frappe_comment_xt/js/controls/${name}.js`);
			}
		}
	});
}


export function prepareReviewRequest() {
	const sidebar = ".managed-sidebar";
	const edit = sidebar + ' button[data-action="edit"]';
	const tab = sidebar + ' [role="tab"][data-fieldname="custom_dinext_approvers_tab"]';
	cy.get(sidebar).then(($card) => {
		if ($card.find('button[data-action="review"]').length) return;
		cy.get(edit).click();
		cy.get(tab).click();
		cy.get(sidebar + ' input[data-fieldname="review_requested"][type="checkbox"]').check();
		cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("prepareReviewRequest");
		cy.get(sidebar + ' button[data-action="save-edit"]').click();
		cy.wait("@prepareReviewRequest").its("response.statusCode").should("eq", 200);
		cy.get(edit).should("be.visible");
	});
}

export function impersonateDeskUser({ actor = "Administrator", email, label, reason }) {
	loginDeskSession(actor);
	visitDesk("/app/document-management-console");
	cy.intercept("POST", "**/api/method/frappe.core.doctype.user.user.impersonate").as("switchDeskUser");
	cy.window().should(win => expect(win.frappe?.boot?.versions).to.be.an("object")).then(win => {
		if (Object.hasOwn(win.frappe.boot.versions, "dinext_deputies")) {
			cy.get(".delegation-menu button[data-toggle='dropdown']").click();
			cy.contains(".delegation-menu .dropdown-item", label).click();
		} else {
			expect(actor, "native Frappe impersonation actor").to.equal("Administrator");
			visitDesk("/app/user/" + encodeURIComponent(email));
			cy.window().should(page => expect(page.cur_frm?.doc?.name).to.equal(email)).then(page => {
				const action = encodeURIComponent(page.__("Impersonate"));
				cy.get('.page-actions button[data-label="' + action + '"]').filter(":visible").click();
			});
		}
	});
	cy.get(".modal:visible [data-fieldname='reason'] textarea").type(reason).blur();
	cy.window().should(win => expect(win.cur_dialog?.get_value("reason")).to.equal(reason));
	cy.get(".modal:visible .modal-footer .btn-primary").filter(":visible").click();
	cy.wait("@switchDeskUser").its("response.statusCode").should("eq", 200);
	cy.window().should(win => {
		expect(win.frappe?.session?.user).to.equal(email);
		expect(win.frappe?.boot?.user?.impersonated_by).to.equal(actor);
	});
}

export function expandDesktopSearch() {
	cy.get(".paperless-toolbar .search-box input").focus();
	return cy.get(".paperless-toolbar").should("have.attr", "data-dms-search-open", "true");
}

export function searchDeskDocuments(query) {
	const alias = Cypress._.uniqueId("documentSearch");
	cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*", (request) => {
		if (JSON.parse(request.query.filters).query === query && Number(request.query.start) === 0) {
			request.alias = alias;
		}
	});
	expandDesktopSearch();
	cy.get(".paperless-toolbar .search-box input").clear().type(query).blur();
	return cy.wait("@" + alias, { log: false }).its("response.statusCode").should("eq", 200);
}

export const uploadModal = ".modal.show:visible:has(.file-uploader)";

export function readyDeskDialog(selector) {
	// The visible class is set before Bootstrap emits shown.bs.modal.
	cy.window({ log: false }).should(win => {
		const dialog = win.cur_dialog;
		expect(Boolean(dialog?.display && dialog.$wrapper.is(selector)), "Desk dialog finished opening").to.equal(true);
	});
	return cy.get(selector);
}

export function confirmUpload(label = "Upload") {
	readyDeskDialog(uploadModal).find(".file-preview-container > :first-child").should("be.visible");
	cy.get(uploadModal).contains(".modal-footer button.btn-primary", label).click();
	return cy.get(".modal:has(.file-uploader)").should("not.exist");
}

export function selectUploadFiles(files, { dragDrop = false, confirm = "Upload" } = {}) {
	const source = dragDrop ? ".file-upload-area" : 'input[type="file"]';
	readyDeskDialog(uploadModal).find(source).selectFile(files, dragDrop ? { action: "drag-drop" } : { force: true });
	return confirmUpload(confirm);
}

export function selectRelatedFilterRecord(doctype, name) {
	const modal = ".modal.show";
	cy.window().should(win => {
		expect(win.cur_dialog?.get_field("target_doctype")?.$wrapper.is(":visible")).to.eq(true);
	});
	selectDeskLink(modal + " [data-fieldname='target_doctype']", doctype);
	return selectDeskLink(modal + " [data-fieldname='target_name']", name);
}

export function selectDeskLink(selector, value) {
	cy.get(selector).find("input").clear().type(value, { parseSpecialCharSequences: false });
	return cy.get(selector).find(".awesomplete [role='option']")
		.filter((_, option) => option.ownerDocument.defaultView.$(option).data("item.autocomplete")?.value === value)
		.first().click();
}
