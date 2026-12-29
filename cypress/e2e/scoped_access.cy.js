import { loginDeskSession, visitDesk } from "../support/desk";
import { action, data, enter, modal, openMenu } from "../support/folders";

const fixture = () => data().scoped;
const endpoint = "/api/method/dinext_dms.folders.";
const settingsUrl = () => "/api/resource/Dinext%20DMS%20Folder%20Access/" + encodeURIComponent(fixture().settings);

describe("Scoped folder permissions and Desk files", () => {
	it("configures explicit permissions using the folder context menu", () => {
		enter();
		const f = fixture();
		cy.intercept("GET", endpoint + "get_folder_access*").as("settings");
		cy.intercept("POST", endpoint + "manage_folder").as("save");
		openMenu(f.label);
		action("access").click();
		cy.wait("@settings").its("response.body.message.inherit").should("eq", true);
		cy.get(modal).find('[data-fieldname="inherit"] .input-area input').should("be.visible").uncheck();
		const roles = '[data-fieldname="full_roles"]';
		cy.get(modal).find(roles + ' [data-toggle="dropdown"]').click();
		cy.get(modal).find(roles + " .dropdown-input-wrapper input").type("Dinext DMS Editor");
		cy.contains(modal + " " + roles + " .selectable-item", "Dinext DMS Editor").should("be.visible").click();
		cy.get(modal).find(".btn-primary").last().click();
		cy.wait("@save").its("response.statusCode").should("eq", 200);
		cy.request(endpoint + "get_folder_access?" + new URLSearchParams({ folder: f.folder }))
			.its("body.message.assignments.full_roles").should("include", "Dinext DMS Editor");
	});

	it("shows separate view and full assignments on the category form", () => {
		loginDeskSession("Administrator");
		visitDesk("/app/document-management-console");
		cy.get(".paperless-toolbar").should("be.visible");
		cy.window().then(win => win.frappe.set_route("Form", "Document Category", fixture().category));
		cy.window().its("cur_frm.doc.name").should("eq", fixture().category);
		cy.get('[data-fieldname="custom_dinext_category_access"] button').should("be.visible").click();
		for (const field of ["read_roles", "read_departments", "full_roles", "full_departments"]) {
			cy.get(modal).find('.frappe-control[data-fieldname="' + field + '"]').should("be.visible");
		}
		cy.get(modal).find('[data-fieldname="full_roles"]').should("contain.text", "Dinext DMS Editor");
	});

	it("rejects direct REST reads and writes for the administrator", () => {
		loginDeskSession("Administrator");
		cy.request({ url: settingsUrl(), failOnStatusCode: false }).its("status").should("eq", 403);
		visitDesk("/app");
		cy.window().then(win => cy.request({
			method: "PUT", url: settingsUrl(), headers: { "X-Frappe-CSRF-Token": win.frappe.csrf_token },
			body: { inherit: 0 }, failOnStatusCode: false,
		})).its("status").should("eq", 403);
	});

	it("rejects settings requests from a reader", () => {
		loginDeskSession(data().reader);
		cy.request({
			url: endpoint + "get_folder_access?" + new URLSearchParams({ folder: fixture().folder }),
			failOnStatusCode: false,
		}).its("status").should("eq", 403);
	});

	it("hides a closed DMS original in a project that still has ordinary attachments", () => {
		loginDeskSession(data().reader);
		visitDesk("/app/project/" + encodeURIComponent(data().project));
		cy.get(".form-attachments").should("contain.text", fixture().ordinary_name)
			.and("not.contain.text", fixture().protected_name);
		const args = new URLSearchParams({ doctype: "Project", name: data().project });
		cy.request("/api/method/frappe.desk.form.load.get_docinfo?" + args).then(({ body }) => {
			expect(JSON.stringify(body.docinfo)).to.include(fixture().ordinary_file)
				.and.not.to.include(fixture().protected_file)
				.and.not.to.include(fixture().protected_url);
		});
	});

	it("denies File REST access and both original URLs to an unauthorized reader", () => {
		loginDeskSession(data().reader);
		const f = fixture();
		const file = "/api/resource/File/" + encodeURIComponent(f.protected_file);
		cy.request({ url: file, failOnStatusCode: false, followRedirect: false }).then(response => {
			expect(response.status).to.be.oneOf([403, 404]);
			expect(JSON.stringify(response.body)).not.to.include(f.protected_name);
		});
		for (const url of [f.protected_url, f.public_url]) {
			cy.request({ url, failOnStatusCode: false, followRedirect: false }).then(response => {
				expect(String(response.body)).not.to.include(f.protected_content);
				const html = String(response.headers["content-type"]).includes("text/html");
				expect(response.status >= 400 || html, "the URL does not produce a file response").to.equal(true);
			});
		}
	});

	it("opens the registered File at the authorized revision for its editor", () => {
		loginDeskSession(data().editor);
		visitDesk("/app/file/" + encodeURIComponent(fixture().protected_file));
		cy.location("pathname").should("contain", "/app/document-management-console");
		cy.request("/api/method/dinext_dms.desk_attachments.resolve_file?"
			+ new URLSearchParams({ file: fixture().protected_file })).its("body.message")
			.should("deep.equal", { document: fixture().document, revision: fixture().revision });
		cy.request(fixture().protected_url).its("body").should("eq", fixture().protected_content);
	});
});
