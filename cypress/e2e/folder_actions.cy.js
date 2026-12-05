import { expandDesktopSearch, selectDeskLink, selectUploadFiles } from "../support/desk";
import {
	toggle, trail, data, modal, menu, row, action, enter, folderRow, focusFolderControl, openMenu,
	openParentForCreate, openFolder, checkFolderPage, checkField, checkMenuHeader, submit, createFolder,
} from "../support/folders";

function rightClickFolder(label) {
	focusFolderControl(label);
	folderRow(label).should($row => {
		const element = $row[0];
		const box = element.getBoundingClientRect();
		const hit = element.ownerDocument.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
		expect(element.contains(hit), "folder row receives the context click").to.equal(true);
	}).rightclick({ scrollBehavior: false });
	return cy.get(menu).should("be.visible");
}

function linkArgs(request) {
	return typeof request.body === "string" ? Object.fromEntries(new URLSearchParams(request.body)) : request.body || {};
}

describe("Folder and document actions in the native DMS console", () => {
	it("creates, renames, moves and deletes an empty folder using the same menu with keyboard and touch", () => {
		const f = data();
		const title = "DMS-LOCAL-DEMO Folder " + Date.now();
		const renamed = title + " renamed";
		let canMoveToRoot;
		enter();
		openParentForCreate(f, page => {
			expect(page.can_move_to_root).to.be.a("boolean");
			canMoveToRoot = page.can_move_to_root;
		});
		createFolder(title);
		rightClickFolder(title);
		cy.window().then(win => win.dispatchEvent(new win.Event("scroll")));
		checkMenuHeader(title, "Public");
		cy.focused().trigger("keydown", { key: "Escape" });
		cy.get(menu).should("not.exist");
		folderRow(title).find("[data-dms-folder-menu]").should("have.focus");
		rightClickFolder(title);
		action("edit").should("be.visible").click({ scrollBehavior: false });
		cy.get(modal + ' [data-fieldname="title"] input').clear().type(renamed);
		checkField("is_private").check();
		submit();
		rightClickFolder(renamed);
		checkMenuHeader(renamed, "Private");
		cy.focused().trigger("keydown", { key: "Escape" });
		cy.get(menu).should("not.exist");
		row(renamed).find("[data-dms-open-folder]").focus().trigger("keydown", { key: "F10", shiftKey: true });
		checkMenuHeader(renamed, "Private");
		cy.focused().trigger("keydown", { key: "Escape" });
		row(renamed).find("[data-dms-open-folder]").should("have.focus").trigger("keydown", { key: "ContextMenu" });
		action("move").should("be.visible").click({ scrollBehavior: false });
		cy.window().should(win => {
			const field = win.cur_dialog?.get_field("parent")?.df;
			expect(field?.fieldtype).to.equal("Link");
			expect(field.filter_description, "native description for the custom move filter").to.be.a("string").and.not.be.empty;
			expect(Boolean(field.reqd), "destination is required without permission to move to Home").to.equal(!canMoveToRoot);
			expect((field.description || "").includes("Home")).to.equal(canMoveToRoot);
		});
		cy.intercept("POST", "**/api/method/frappe.desk.search.search_link", request => {
			const args = linkArgs(request);
			if (args.doctype === "File" && args.txt === f.child) request.alias = "moveChoices";
		});
		cy.intercept("POST", "**/api/method/frappe.client.validate_link", request => {
			const args = linkArgs(request);
			if (args.doctype === "File" && args.docname === f.child) request.alias = "moveDestination";
		});
		cy.intercept("POST", "**/api/method/dinext_dms.folders.manage_folder", request => {
			if (linkArgs(request).operation === "move") request.alias = "folderMoved";
		});
		selectDeskLink(modal + ' [data-fieldname="parent"]', f.child);
		cy.wait("@moveChoices", { responseTimeout: 120000, log: false }).then(({ request, response }) => {
			expect(linkArgs(request).query).to.equal("dinext_dms.folders.get_folder_options");
			expect(response?.statusCode, "native File link search").to.equal(200);
			const option = response.body.message.find(item => item.value === f.child);
			expect(option?.description, "folder title for the selected File name").to.equal(f.child_label);
		});
		cy.wait("@moveDestination", { responseTimeout: 120000, log: false }).then(({ response }) => {
			expect(response?.statusCode, "native File link validation").to.equal(200);
			expect(response.body.message?.name === f.child, "validated destination matches the chosen folder").to.equal(true);
		});
		cy.window().should(win => {
			const dialog = win.cur_dialog;
			expect(dialog?.title, "current folder dialog").to.equal("Move Folder");
			expect(dialog.get_value("parent") === f.child, "selected move destination").to.equal(true);
			const button = dialog.get_primary_btn()[0];
			expect(button.textContent.trim(), "native primary action").to.equal("Move");
			const bounds = button.getBoundingClientRect();
			const hit = win.document.elementFromPoint(bounds.left + bounds.width / 2, bounds.top + bounds.height / 2);
			expect(button.contains(hit), "Move remains accessible after choosing the File link").to.equal(true);
		}).then(win => {
			cy.wrap(win.cur_dialog.get_primary_btn(), { log: false }).should("be.visible").click({ scrollBehavior: false });
		});
		cy.wait("@folderMoved", { responseTimeout: 120000, log: false }).then(({ response }) => {
			expect(response?.statusCode, "folder move HTTP status").to.equal(200);
			expect(response.body.message?.parent === f.child, "folder moved to the chosen destination").to.equal(true);
		});
		cy.get(".paperless-content").should("not.contain.text", renamed);
		checkFolderPage(f.child, f.child_label, () => openFolder(f.child_label), page => {
			expect(page.items.some(item => item.is_folder && item.title === renamed),
				"the destination contains the moved folder").to.equal(true);
		});
		for (const width of [320, 390]) {
			cy.viewport(width, 844);
			openMenu(renamed);
			checkMenuHeader(renamed, "Private");
			for (const theme of ["dark", "light"]) {
				cy.window().then(win => win.frappe.ui.set_theme(theme));
				cy.get("html").should("have.attr", "data-theme", theme);
				action("delete").should("be.visible");
				cy.get(menu).should($menu => {
					const element = $menu[0];
					const box = element.getBoundingClientRect();
					expect(box.left).to.be.at.least(0);
					expect(box.right).to.be.at.most(width);
					expect(box.top).to.be.at.least(0);
					expect(box.bottom).to.be.at.most(element.ownerDocument.defaultView.innerHeight);
				}).then($menu => {
					const box = $menu[0].getBoundingClientRect();
					const clip = { x: Math.ceil(box.left), y: Math.ceil(box.top), width: Math.floor(box.width), height: Math.floor(box.height) };
					cy.screenshot("folder-menu-" + width + "-" + theme, {
						capture: "viewport", clip, overwrite: true, disableTimersAndAnimations: false,
					});
				});
			}
			cy.focused().trigger("keydown", { key: "Escape" });
			cy.get(menu).should("not.exist");
			row(renamed).find("[data-dms-folder-menu]").should("have.focus");
		}
		openMenu(renamed);
		action("delete").should("be.visible").click({ scrollBehavior: false });
		submit();
		cy.get(".paperless-content").should("not.contain.text", renamed);
		cy.get(trail).find("[data-folder-up]").click();
		openMenu(f.child_label);
		action("delete").should("not.exist");
		cy.focused().type("{esc}");
		cy.get(menu).should("not.exist");
		cy.get("html").should($html => expect($html[0].scrollWidth).to.be.at.most(390));
	});

	it("assigns the current folder through New Document and changes it in the standard Folder field", () => {
		const f = data();
		const title = "DMS-LOCAL-DEMO Filed " + Date.now();
		enter();
		row(f.parent_label).click();
		expandDesktopSearch();
		cy.contains(".paperless-toolbar button", "New Document").click();
		cy.window({ log: false }).should(win => {
			const dialog = win.cur_dialog;
			expect(dialog?.title).to.equal("New Document");
			expect(dialog.display, "native New Document dialog finished opening").to.equal(true);
		});
		const createFolderControl = modal + ' [data-fieldname="folder"]';
		cy.get(createFolderControl + " input").should("have.value", f.parent);
		cy.intercept("POST", "**/api/method/frappe.desk.search.search_link", req => {
			const args = linkArgs(req);
			if (args.doctype === "File" && args.txt === "Home/Attachments") req.alias = "systemFolderOptions";
		});
		cy.get(createFolderControl + " input").clear();
		cy.get(createFolderControl + " input").type("Home/Attachments").should("have.value", "Home/Attachments");
		cy.wait("@systemFolderOptions", { requestTimeout: Cypress.config("defaultCommandTimeout") }).then(({ request, response }) => {
			expect(linkArgs(request).query).to.equal("dinext_dms.folders.get_folder_options");
			expect(response.statusCode).to.equal(200);
			expect(response.body.message.map(option => option.value)).not.to.include("Home/Attachments");
		});
		selectDeskLink(createFolderControl, f.parent);
		cy.get(modal + ' [data-fieldname="title"] input').type(title);
		cy.get(modal + ' [data-fieldname="category"] select').select(f.category);
		cy.get(modal + ' [data-fieldname="company"] select').select(f.company);
		selectDeskLink(modal + ' [data-fieldname="primary_doctype"]', "Project");
		selectDeskLink(modal + ' [data-fieldname="primary_name"]', f.project);
		cy.window().should((win) => {
			expect(win.cur_dialog?.get_value("primary_name")).to.eq(f.project);
		});
		cy.get(modal + ' [data-fieldname="choose_original"] button').should("be.enabled").click();
		selectUploadFiles({ contents: Cypress.Buffer.from("Synthetic folder acceptance"), fileName: "filed.txt", mimeType: "text/plain" });
		cy.intercept("POST", "**/api/method/dinext_dms.api.ingest").as("ingested");
		submit();
		cy.wait("@ingested").its("response.statusCode").should("eq", 200);
		const folderControl = ".dms-card-layout [data-fieldname=folder]";
		function startFolderEdit(expected) {
			cy.get(".managed-sidebar [data-action=edit]").click();
			cy.get(folderControl).then($field => {
				const id = $field.closest(".tab-pane").attr("aria-labelledby");
				if (id) cy.get("#" + CSS.escape(id)).click();
			});
			cy.get(folderControl + " input").should("have.value", expected);
		}
		startFolderEdit(f.parent);
		cy.intercept("POST", "**/api/method/frappe.desk.search.search_link", req => {
			if (linkArgs(req).doctype === "File") req.alias = "editFolderOptions";
		});
		selectDeskLink(folderControl, f.child);
		cy.wait("@editFolderOptions").then(({ request, response }) => {
			expect(linkArgs(request).query).to.equal("dinext_dms.folders.get_folder_options");
			expect(response.statusCode).to.equal(200);
		});
		cy.get(".paperless-toolbar .search-box input").focus();
		cy.get(toggle).click().should("have.attr", "aria-pressed", "true");
		cy.get(".dms-inline-edit-notice").should("contain.text", "Save or cancel");
		row(f.child_label).click();
		cy.get(trail).should("contain.text", f.parent_label).and("not.contain.text", f.child_label);
		cy.get(folderControl + " input").should("have.value", f.child);
		cy.get(".managed-sidebar [data-action=cancel-edit]").click();
		cy.get(".managed-sidebar [data-action=cancel-edit]").should("not.exist");
		cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("savedFolder");
		startFolderEdit(f.parent);
		cy.get(folderControl + " input").clear().blur();
		cy.get(".managed-sidebar [data-action=save-edit]").click();
		cy.wait("@savedFolder", { log: false }).its("response.statusCode").should("eq", 200);
		startFolderEdit("");
		selectDeskLink(folderControl, f.child);
		cy.get(".managed-sidebar [data-action=save-edit]").click();
		cy.wait("@savedFolder", { log: false }).its("response.statusCode").should("eq", 200);
		cy.get(".managed-sidebar [data-action=submit]").click();
		cy.get("#dms-console-revision option:checked").should("contain.text", "Submitted");
		cy.get(".managed-sidebar .btn-close-sidebar").click();
		row(f.child_label).click();
		row(title).should("be.visible");
	});
});
