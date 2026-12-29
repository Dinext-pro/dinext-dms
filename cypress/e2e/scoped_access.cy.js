import { checkSubjectPickers, chooseSubject, setDeskTheme, subjectPicker } from "../support/access_settings";
import { loginDeskSession, readyDeskDialog, visitDesk } from "../support/desk";
import { action, base, checkField, data, modal, openMenu, submit, trail } from "../support/folders";

const fixture = () => data().scoped;
const endpoint = "/api/method/dinext_dms.folders.";
const editorRole = "Dinext DMS Editor";
const categoryForm = ".dms-category-permissions:visible";
const folderDialog = '.modal.show:visible:has([data-fieldname="inherit"])';
const saveCategory = ".page-head:visible .primary-action";
const settingsUrl = () => "/api/resource/Dinext%20DMS%20Folder%20Access/" + encodeURIComponent(fixture().settings);

function getFolderAccess(folder) {
	return cy.request(endpoint + "get_folder_access?" + new URLSearchParams({ folder })).its("body.message");
}

function enterAccessFolders(user = data().editor) {
	loginDeskSession(user);
	visitDesk(base + "?" + new URLSearchParams({ folder_mode: "1", folder: fixture().parent }));
	cy.get(trail).should("contain.text", fixture().parent_label);
}

function openFolderSettings(label) {
	openMenu(label);
	action("access").should("not.exist");
	action("edit").click({ scrollBehavior: false });
	return readyDeskDialog(folderDialog);
}

function openCategory(user = "Administrator") {
	loginDeskSession(user);
	visitDesk("/app/document-category/" + encodeURIComponent(fixture().editable_category));
	cy.window().its("cur_frm.doc.name").should("eq", fixture().editable_category);
}

function savedCategory() {
	return cy.request("/api/resource/Document%20Category/" + encodeURIComponent(fixture().editable_category))
		.its("body.data");
}

describe("Scoped folder permissions and Desk files", () => {
	it("saves a folder name and its access in one edit from the existing menu", () => {
		enterAccessFolders();
		const f = fixture();
		const renamed = f.label + " renamed";
		cy.intercept("POST", endpoint + "manage_folder").as("save");
		openFolderSettings(f.label);
		cy.get(folderDialog).find('[data-fieldname="title"] input').should("have.value", f.label);
		cy.get(folderDialog).find(".dms-inherited-permissions").should("contain.text", f.parent_label);
		checkField("inherit").should("be.checked").uncheck();
		checkSubjectPickers(folderDialog);
		chooseSubject(folderDialog, "full_roles", editorRole, editorRole, true);
		chooseSubject(folderDialog, "read_departments", f.token, f.department);
		cy.get(folderDialog).find('[data-fieldname="title"] input').clear().type(renamed);
		submit();
		cy.wait("@save").then(({ request, response }) => {
			const fields = new URLSearchParams(request.body);
			expect(fields.get("title")).to.equal(renamed);
			expect(JSON.parse(fields.get("access")).assignments).to.deep.include({
				full_roles: [editorRole], read_departments: [f.department],
			});
			expect(response.statusCode).to.equal(200);
			getFolderAccess(response.body.message.name).its("assignments.read_departments").should("deep.equal", [f.department]);
		});
		cy.get(folderDialog).should("not.exist");
		openFolderSettings(renamed);
		cy.contains(subjectPicker(folderDialog, "read_departments") + " .tb-selected-value", f.department).should("be.visible");
	});

	it("sets explicit access when creating a folder", () => {
		enterAccessFolders();
		const title = fixture().label + " created";
		cy.intercept("POST", endpoint + "manage_folder").as("saveNew");
		cy.get("[data-dms-new-folder]").should("be.visible").click({ scrollBehavior: false });
		readyDeskDialog(folderDialog);
		cy.get(folderDialog).find('[data-fieldname="title"] input').type(title);
		checkField("inherit").uncheck();
		chooseSubject(folderDialog, "full_roles", editorRole);
		submit();
		cy.wait("@saveNew").then(({ response }) => {
			expect(response.statusCode).to.equal(200);
			getFolderAccess(response.body.message.name).should(({ inherit, assignments }) => {
				expect(inherit).to.equal(false);
				expect(assignments.full_roles).to.deep.equal([editorRole]);
			});
		});
		cy.get(folderDialog).should("not.exist");
		openFolderSettings(title);
		checkField("inherit").check();
		cy.get(folderDialog).find(".dms-inherited-permissions").should("contain.text", fixture().parent_label);
		submit();
		cy.wait("@saveNew").its("response.statusCode").should("eq", 200);
	});

	it("discards unsaved folder name and access changes when the edit window closes", () => {
		enterAccessFolders();
		const f = fixture();
		getFolderAccess(f.second).then(original => {
			openFolderSettings(f.second_label);
			cy.get(folderDialog).find('[data-fieldname="title"] input').type(" draft");
			checkField("inherit").uncheck();
			chooseSubject(folderDialog, "full_roles", editorRole);
			cy.get(folderDialog).find(".modal-header .btn-modal-close").click();
			cy.get(folderDialog).should("not.exist");
			getFolderAccess(f.second).should("deep.equal", original);
			openFolderSettings(f.second_label);
			cy.get(folderDialog).find('[data-fieldname="title"] input').should("have.value", f.second_label);
		});
	});

	it("preserves the saved folder name and access after a concurrent update", () => {
		enterAccessFolders();
		const f = fixture();
		getFolderAccess(f.second).then(original => {
			openFolderSettings(f.second_label);
			cy.get(folderDialog).find('[data-fieldname="title"] input').type(" stale");
			checkField("inherit").uncheck();
			chooseSubject(folderDialog, "full_roles", editorRole);
			cy.window().then(win => cy.request({
				method: "POST", url: endpoint + "manage_folder", log: false,
				headers: { "X-Frappe-CSRF-Token": win.frappe.csrf_token },
				body: { operation: "update", folder: f.second, access: {
					inherit: false, version: original.version,
					assignments: { ...original.assignments, full_roles: [editorRole], read_roles: [f.view_role] },
				}},
			})).its("status").should("eq", 200);
			getFolderAccess(f.second).its("version").should("not.eq", original.version);
		});
		cy.intercept("POST", endpoint + "manage_folder").as("saveStale");
		submit();
		cy.wait("@saveStale").its("response.statusCode").should("eq", 409);
		cy.get(folderDialog).find('[data-fieldname="feedback"][role="alert"]').should("contain.text", "Folder access changed");
		getFolderAccess(f.second).its("assignments.read_roles").should("deep.equal", [f.view_role]);
	});

	it("shows full-width Russian folder pickers on a dark mobile Desk", () => {
		enterAccessFolders(fixture().manager);
		cy.window().its("frappe.boot.lang").should("eq", "ru");
		openFolderSettings(fixture().localized_label);
		cy.viewport(390, 844);
		setDeskTheme("dark");
		cy.get(folderDialog).find(".modal-title").should("have.text", "Изменить папку");
		checkField("inherit").then($input => {
			if ($input.prop("checked")) cy.wrap($input).uncheck();
		});
		cy.contains(folderDialog + " .section-head", "Только просмотр").should("be.visible");
		cy.get(folderDialog).find('input[placeholder="Найти подразделение"]:visible').should("have.length", 2);
		checkSubjectPickers(folderDialog);
	});

	it("lets a category editor select a department with the category form permission", () => {
		openCategory(fixture().manager);
		cy.window().its("frappe.boot.lang").should("eq", "ru");
		chooseSubject(categoryForm, "read_departments", fixture().token, fixture().department, true);
	});

	it("edits and saves category permissions within the category card", () => {
		openCategory();
		setDeskTheme("light");
		cy.get(modal).should("not.exist");
		checkSubjectPickers(categoryForm);
		const readRoles = subjectPicker(categoryForm, "read_roles");
		cy.contains(readRoles + " .tb-selected-value", fixture().view_role).should("be.visible");
		cy.contains(subjectPicker(categoryForm, "full_roles") + " .tb-selected-value", editorRole).should("be.visible");
		cy.contains(readRoles + " .tb-selected-value", fixture().view_role).click();
		cy.contains(readRoles + " .tb-selected-value", fixture().view_role).should("not.exist");
		chooseSubject(categoryForm, "full_roles", fixture().view_role);
		chooseSubject(categoryForm, "read_departments", fixture().token, fixture().department, true);
		cy.intercept("POST", "**/api/method/frappe.desk.form.save.savedocs").as("saveCategory");
		cy.window().should(win => {
			expect(win.cur_frm.is_dirty(), "changing assignments enables standard form save").to.equal(true);
		}).then(win => win.cur_frm.save());
		cy.wait("@saveCategory").its("response.statusCode").should("eq", 200);
		savedCategory().should(doc => {
			expect(doc.custom_dinext_full_roles.map(row => row.role)).to.include.members([editorRole, fixture().view_role]);
			expect(doc.departments_with_access.map(row => row.department)).to.deep.equal([fixture().department]);
			expect(doc.custom_dinext_full_departments || []).to.deep.equal([]);
		});
		cy.window().then(win => win.cur_frm.reload_doc());
		cy.contains(subjectPicker(categoryForm, "read_departments") + " .tb-selected-value", fixture().department)
			.should("be.visible");
	});

	it("discards a category draft on reload and rejects overlapping access levels", () => {
		openCategory();
		const field = subjectPicker(categoryForm, "read_roles");
		chooseSubject(categoryForm, "read_roles", editorRole);
		cy.get(saveCategory).should("be.enabled").click();
		cy.contains(modal, "Choose one access level per role or department.").should("be.visible");
		savedCategory().should(doc => expect(doc.roles_with_access.filter(row => row.role === editorRole)).to.have.length(1));
		cy.get(modal).find(".modal-header .btn-modal-close").click();
		cy.window().then(win => win.cur_frm.reload_doc());
		cy.contains(field + " .tb-selected-value", editorRole).should("not.exist");
		cy.contains(subjectPicker(categoryForm, "full_roles") + " .tb-selected-value", editorRole).should("be.visible");
	});

	it("shows saved category assignments as read-only to users without category write access", () => {
		openCategory(data().reader);
		const host = '[data-fieldname="custom_dinext_category_access"]:visible';
		cy.get(host).should("contain.text", editorRole);
		cy.get(host).find("input, button").should("not.exist");
		cy.window().then(win => cy.request({
			method: "PUT",
			url: "/api/resource/Document%20Category/" + encodeURIComponent(fixture().editable_category),
			headers: { "X-Frappe-CSRF-Token": win.frappe.csrf_token },
			body: { only_me: 1 },
			failOnStatusCode: false,
		})).its("status").should("eq", 403);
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
			url: endpoint + "get_folder_access?" + new URLSearchParams({ folder: fixture().second }),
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
