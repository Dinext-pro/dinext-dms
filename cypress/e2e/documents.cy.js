const api = "/api/method/dinext_dms.api.";
const author = "dms-editor@example.test";
const company = "DMS Acceptance Company";
const archive = "DMS Acceptance Archive";
const controlled = "DMS Acceptance Controlled";
let deskVisits = 0;

function login(user = author) {
	cy.clearAllCookies();
	cy.request({
		method: "POST", url: "/api/method/login", log: false,
		body: { usr: user, pwd: Cypress.env("dmsPassword") },
	});
}

function visitDesk(path) {
	const controls = ["replies", "timeline", "comment"];
	const prefix = "comment_" + ++deskVisits + "_";
	for (const name of controls) {
		cy.intercept("GET", "**/assets/frappe_comment_xt/js/controls/" + name + ".js*").as(prefix + name);
	}
	cy.visit(path);
	cy.document().then((doc) => {
		if (doc.querySelector('script[src*="/assets/frappe_comment_xt/js/frappe_comment_xt.js"]')) {
			cy.wait(controls.map((name) => "@" + prefix + name));
		}
	});
}

function newDraft(title, category) {
	visitDesk("/app/dinext-documents");
	cy.get(".page-actions").contains("New Document").click();
	cy.get(".modal:visible").within(() => {
		cy.get('[data-fieldname="title"] input').type(title);
		cy.get('[data-fieldname="category"] select').select(category);
		cy.get('[data-fieldname="company"] select').select(company);
		cy.get('input[type="file"]').selectFile({
			contents: Cypress.Buffer.from("Synthetic archive file for Cypress"),
			fileName: "acceptance.txt",
			mimeType: "text/plain",
		});
		cy.contains("button", "Save Draft").click();
	});
	cy.get(".dinext-dms-card").contains("Working Revision").should("be.visible");
}

describe("Dinext documents", () => {
	beforeEach(() => login());

	it("registers a scanned document in the archive", () => {
		const title = "Archive acceptance " + Date.now();
		newDraft(title, archive);
		cy.get(".dinext-dms-card").contains("button", "Register").click();
		cy.get(".dinext-dms-card").contains("Effective Revision").should("be.visible");
		cy.get(".dinext-dms-card").contains("Revision 1 · Registered").should("be.visible");
		cy.get(".dinext-dms-card").contains("a", "Download Original").invoke("attr", "href").then((url) => {
			cy.request(url).its("body").should("eq", "Synthetic archive file for Cypress");
		});
		cy.contains("button", "All Documents").click();
		cy.get(".dinext-dms-query").type(title);
		cy.get(".dinext-dms-actions").contains("button", "Search").click();
		cy.get(".dinext-dms-list-row").contains(title).should("be.visible");
	});

	it("sends a fixed revision to the existing approval queue", () => {
		newDraft("Controlled acceptance " + Date.now(), controlled);
		cy.get(".dinext-dms-card").contains("button", "Request Review").click();
		cy.get(".dinext-dms-card").contains("Revision 1 · Pending Approval").should("be.visible");
		cy.get(".dinext-dms-card[data-revision]").invoke("attr", "data-revision").then((revision) => {
			cy.get(".dinext-dms-card").contains("a", "Open Revision").should("have.attr", "href",
				"/app/dinext-document-revision/" + revision);
			login("dms-reviewer-1@example.test");
			visitDesk("/app/dinext-document-revision/" + revision);
			cy.contains("Download Original").should("be.visible");
			cy.request(api + "read_revision?revision=" + revision).its("status").should("eq", 200);
		});
	});

	it("keeps the document workspace usable when switching the Desk theme", () => {
		visitDesk("/app/dinext-documents");
		cy.get(".dinext-dms-query").should("be.visible");
		cy.window().then((win) => win.frappe.ui.set_theme("dark"));
		cy.get("html").should("have.attr", "data-theme", "dark");
		cy.get(".dinext-dms-actions").contains("button", "Search").should("be.visible");
		cy.window().then((win) => win.frappe.ui.set_theme("light"));
		cy.get("html").should("have.attr", "data-theme", "light");
		cy.get(".dinext-dms-query").type("Archive").should("have.value", "Archive");
	});
});
