import { expandDesktopSearch, impersonateDeskUser, loginDeskSession, visitDesk } from "../support/desk";
import {
	base, listing, toggle, trail, editor, data, modal, row, action, home, openRoot, enter, openFolder,
	openMenu, checkFolderPage, openParentForCreate, checkField, checkMenuHeader, submit, createFolder,
} from "../support/folders";

function saveNamedFolderView(name) {
	cy.intercept("POST", "**/api/method/dinext_dms.console.save_saved_view*").as("savedFolderView");
	cy.get('.saved-view-box button[title="Save current view"]').click();
	cy.get(modal + ' [data-fieldname="view_name"] input').should("be.visible").clear().type(name).should("have.focus");
	cy.window().should(win => {
		expect(win.cur_dialog?.get_value("view_name"), "name in the native prompt").to.equal(name);
	}).then(win => {
		cy.wrap(win.cur_dialog.get_primary_btn(), { log: false }).should("be.visible").click({ scrollBehavior: false });
	});
	return cy.wait("@savedFolderView", { responseTimeout: 120000, log: false }).then(({ response }) => {
		expect(response?.statusCode, "saving the owner's view: " + (response?.body?.exc_type || "HTTP")).to.equal(200);
		expect(response.body.message?.view_name).to.equal(name);
	});
}

describe("Folder views and delegated access in the native DMS console", () => {
	it("restores a saved folder, layout and sort and asks for an explicit choice when the saved folder disappears", () => {
		const f = data();
		const title = "DMS-LOCAL-DEMO Saved folder " + Date.now();
		const view = "DMS-LOCAL-DEMO Folder view " + Date.now();
		const select = ".saved-view-box select";
		enter();
		openParentForCreate(f);
		createFolder(title);
		openFolder(title);
		expandDesktopSearch();
		cy.get('.view-toggles [title="List Cards"]').click();
		cy.get('.paperless-toolbar select[aria-label="Sort"]').select("title_desc");
		saveNamedFolderView(view);
		cy.get(select + " option:selected").should("have.text", view);
		cy.reload();
		cy.get(select + " option:selected").should("have.text", view);
		cy.get(trail).should("contain.text", title);
		cy.get('.view-toggles [title="List Cards"]').should("have.class", "active");
		cy.get('.paperless-toolbar select[aria-label="Sort"]').should("have.value", "title_desc");
		checkFolderPage(f.parent, f.parent_label, () => cy.get(trail + " [data-folder-up]").click(), page => {
			const savedFolder = page.items.find(item => item.is_folder && item.title === title);
			expect(Boolean(savedFolder), "saved folder listed under its parent").to.equal(true);
			expect(Boolean(savedFolder.can_write), "effective editor can edit the saved folder").to.equal(true);
		});
		cy.window().then(win => win.history.back());
		cy.get(trail + ' [aria-current="page"]').should("have.text", title);
		cy.get(select + " option:selected").should("have.text", view);
		cy.window().then(win => win.history.forward());
		cy.get(trail + ' [aria-current="page"]').should("have.text", f.parent_label);
		cy.get(select + " option:selected").should("have.text", view);
		openMenu(title);
		action("edit").should("be.visible").click({ scrollBehavior: false });
		checkField("is_dms").should("be.checked").uncheck();
		submit();
		cy.get(".paperless-content").should("not.contain.text", title);
		cy.reload();
		cy.get(select + " option:selected").should("have.text", view);
		cy.get(".paperless-content [role=status]").should("contain.text", "This folder is unavailable");
		cy.get(trail).should("not.contain.text", title);
		cy.get(".paperless-content .paperless-card, .paperless-content .paperless-large-card").should("not.exist");
		cy.get(".paperless-toolbar > .btn-refresh:has(.fa-refresh)").click();
		cy.get(".paperless-content [role=status]").should("be.visible");
		home();
		row(f.parent_label).should("be.visible");
		expandDesktopSearch();
		cy.get(select).select(view);
		cy.get('.saved-view-box button[title="Delete saved view"]').click();
		submit();
		cy.get(select).should("not.contain.text", view);
	});

	it("opens a legacy saved view without folder or sorting fields in the flat native list", () => {
		const f = data();
		const name = "DMS-LOCAL-DEMO Legacy folders " + Date.now();
		const select = ".saved-view-box select";
		loginDeskSession(editor);
		visitDesk(base + "?" + new URLSearchParams({ query: f.outside_title }));
		row(f.outside_title).should("be.visible");
		cy.get('.view-toggles [title="Table View"]').click();
		saveNamedFolderView(name);
		cy.get(select + " option:selected").should("have.text", name);
		cy.get(select).invoke("val").then(id => {
			const resource = "/api/resource/Document%20Saved%20View/" + encodeURIComponent(id);
			loginDeskSession("Administrator");
			cy.request({ url: resource, log: false }).then(({ body: { data: view } }) => {
				expect(view).to.include({ view_name: name, user: editor });
				const fields = JSON.parse(view.filters_json);
				for (const key of ["folder_mode", "folder", "sort_by"]) delete fields[key];
				cy.request({ method: "PUT", url: resource, body: { filters_json: JSON.stringify(fields) }, log: false })
					.its("status").should("eq", 200);
			});
		});
		loginDeskSession(editor);
		visitDesk(base);
		expandDesktopSearch();
		cy.get(select).select(name);
		cy.get(toggle).should("have.attr", "aria-pressed", "false");
		cy.get(trail).should("not.exist");
		cy.get(".paperless-toolbar .search-box input").should("have.value", f.outside_title);
		cy.get('.paperless-toolbar select[aria-label="Sort"]').should("have.value", "modified_desc");
		cy.contains(".paperless-list tr", f.outside_title).should("be.visible");
		cy.get('.saved-view-box button[title="Delete saved view"]').click();
		submit();
		cy.get(select).should("not.contain.text", name);
	});

	it("uses the substituted reader's folder rights in the menu and in search", () => {
		const f = data();
		const token = Date.now();
		const hidden = "DMS-LOCAL-DEMO Access " + token;
		const view = "DMS-LOCAL-DEMO Reader view " + token;
		const select = ".saved-view-box select";
		let folderId, viewId;

		const visitFolder = () => cy.then(() => {
			visitDesk(base + "?" + new URLSearchParams({ folder_mode: "1", folder: folderId }));
		});
		function asOwner(args) {
			loginDeskSession(editor);
			visitFolder();
			return cy.window().should(win => {
				expect(win.frappe?.session?.user).to.equal(editor);
			}).then(win => win.frappe.xcall("dinext_dms.folders.manage_folder", { ...args, folder: folderId }));
		}
		function checkRedaction(response) {
			const body = JSON.stringify(response);
			expect(body.includes(folderId), "revoked File path absent from the response").to.equal(false);
			expect(body.includes(hidden), "revoked folder label absent from the response").to.equal(false);
		}

		enter();
		openParentForCreate(f);
		cy.intercept("POST", "**/api/method/dinext_dms.folders.manage_folder").as("newReaderFolder");
		createFolder(hidden);
		cy.wait("@newReaderFolder", { log: false }).then(({ response }) => {
			expect(response?.statusCode).to.equal(200);
			folderId = response.body.message.name;
			expect(Boolean(folderId), "created File identifier").to.equal(true);
		});

		loginDeskSession(f.reader);
		visitFolder();
		cy.window().should(win => {
			expect(win.frappe?.session?.user).to.equal(f.reader);
			expect(Boolean(win.frappe.boot.user?.impersonated_by), "reader signed in directly").to.equal(false);
		});
		cy.get(trail + ' [aria-current="page"]').should("have.text", hidden);
		expandDesktopSearch();
		saveNamedFolderView(view);
		cy.get(select + " option:selected").should("have.text", view).invoke("val").then(id => {
			viewId = id;
		});

		asOwner({ operation: "update", is_private: 1 }).then(result => {
			expect(result.name === folderId, "owner changed privacy on the saved File").to.equal(true);
		});
		impersonateDeskUser({ email: f.reader, label: f.reader_label, reason: "Synthetic DMS folder acceptance" });
		cy.intercept("GET", "**/api/method/dinext_dms.console.list_saved_views*").as("revokedViews");
		visitDesk(base);
		cy.wait("@revokedViews", { responseTimeout: 120000, log: false }).then(({ response }) => {
			expect(response?.statusCode).to.equal(200);
			const saved = response.body.message.find(item => item.name === viewId);
			expect(saved?.view_name, "same reader's named view").to.equal(view);
			expect(saved.folder_unavailable).to.equal(true);
			expect(saved.filters).to.equal(null);
			checkRedaction(response.body);
		});
		cy.window().should(win => {
			expect(win.frappe?.boot?.user?.impersonated_by).to.equal("Administrator");
			expect(win.frappe?.session?.user).to.equal(f.reader);
		});
		openRoot();
		row(f.parent_label).click();
		row(f.document_title).should("be.visible");
		cy.get(".paperless-content").should("not.contain.text", hidden);
		openMenu(f.child_label);
		checkMenuHeader(f.child_label, "Public");
		action("open").should("be.visible");
		for (const key of ["edit", "move", "delete"]) action(key).should("not.exist");
		cy.focused().type("{esc}");
		cy.intercept({ method: "GET", pathname: listing }, req => {
			const filters = JSON.parse(req.query.filters);
			if (filters.folder_mode && filters.folder === f.parent && filters.query === hidden) req.alias = "readerSearch";
		});
		cy.get(".paperless-toolbar .search-box input").type(hidden);
		cy.wait("@readerSearch", { responseTimeout: 120000, log: false }).then(({ response }) => {
			expect(response?.statusCode).to.equal(200);
			expect(response.body.message.items.length, "private matches visible to the effective reader").to.equal(0);
		});
		cy.get(".empty-state").should("be.visible");
		cy.get(".paperless-toolbar .search-box input").clear();
		row(f.document_title).should("be.visible");
		expandDesktopSearch();
		cy.get(select).select(view);
		cy.get(".paperless-content [role=status]").should("contain.text", "This folder is unavailable");
		cy.get(trail).should("not.contain.text", hidden);
		cy.get(".paperless-content [data-dms-open-folder]").should("not.exist");
		cy.window().then({ timeout: 120000 }, win => win.frappe.call({
			method: "dinext_dms.console.list_documents", type: "GET",
			args: { filters: JSON.stringify({ folder_mode: true, folder: folderId }), start: 0 },
		})).then(response => {
			expect(response.message.folder_unavailable).to.equal(true);
			expect(response.message.unavailable).to.equal(true);
			expect(response.message.items).to.have.length(0);
			checkRedaction(response);
		});
		cy.window().then(win => win.frappe.xcall("dinext_dms.console.delete_saved_view", { view: viewId }));
		asOwner({ operation: "delete" }).then(result => expect(result.name).to.equal(null));
	});
});
