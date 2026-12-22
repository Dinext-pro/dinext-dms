import { expandDesktopSearch, loginDeskSession, searchDeskDocuments, visitDesk } from "../support/desk";
import {
	base, listing, toggle, trail, editor, data, row, home, openRoot, enter, folderRow,
	focusFolderControl, openFolder, openMenu, checkFolderPage, menu,
} from "../support/folders";

function captureFolderCollage(label, name) {
	focusFolderControl(label);
	folderRow(label).should($row => {
		const element = $row[0];
		const page = element.ownerDocument;
		const title = element.querySelector("[data-dms-open-folder]");
		const images = Array.from(element.querySelectorAll(".dms-folder-collage img"));
		expect(images).to.have.length(4);
		for (const image of images) expect(image.naturalWidth, "loaded folder preview").to.be.greaterThan(0);
		const collage = images[0].parentElement;
		const style = page.defaultView.getComputedStyle(collage);
		expect(style.gridTemplateColumns.split(" ")).to.have.length(2);
		expect(style.gridTemplateRows.split(" ")).to.have.length(2);
		expect(collage.getBoundingClientRect().width).to.be.greaterThan(16);
		for (const part of [title, ...images]) {
			const area = part.getBoundingClientRect();
			const hit = page.elementFromPoint(area.left + area.width / 2, area.top + area.height / 2);
			expect(element.contains(hit), "folder title and four previews unobstructed in the viewport").to.equal(true);
		}
	}).then($row => {
		const element = $row[0];
		const win = element.ownerDocument.defaultView;
		const box = element.getBoundingClientRect();
		const list = element.closest(".paperless-content").getBoundingClientRect();
		const bar = element.ownerDocument.querySelector(".paperless-toolbar").getBoundingClientRect();
		const x = Math.ceil(Math.max(0, list.left, box.left));
		const y = Math.ceil(Math.max(0, list.top, box.top, bar.bottom));
		const width = Math.floor(Math.min(win.innerWidth, list.right, box.right)) - x;
		const height = Math.floor(Math.min(win.innerHeight, list.bottom, box.bottom)) - y;
		cy.screenshot(name, {
			capture: "viewport", clip: { x, y, width, height }, overwrite: true, disableTimersAndAnimations: false,
		});
	});
}

function visitFolderForHistory(folder) {
	loginDeskSession(editor);
	visitDesk(base + "?" + new URLSearchParams({ folder_mode: "1", folder }));
}

describe("Folder browsing in the native DMS console", () => {
	it("shows the folder toggle after the three layouts and keeps flat mode as the default", () => {
		loginDeskSession(editor);
		visitDesk(base);
		cy.get(".view-toggles").nextAll(toggle).first().should("have.attr", "aria-pressed", "false");
		cy.get(trail).should("not.exist");
		cy.get("[data-dms-new-folder]").should("not.exist");
		let rebound = false;
		cy.get("#document-management-vue-app").then($app => {
			const filters = $app[0]._vnode.component.proxy.filters;
			cy.intercept({ method: "GET", pathname: listing, middleware: true }, request => {
				const criteria = JSON.parse(request.query.filters);
				if (!criteria.folder_mode || criteria.folder || criteria.query || Number(request.query.start)) return;
				request.on("before:response", () => {
					// Rebind the native control selections while Vue is awaiting this real root response.
					filters.categories = [...filters.categories];
					filters.tags = [...filters.tags];
					rebound = true;
				});
			});
		});
		openRoot();
		cy.then(() => expect(rebound, "unchanged filters reapplied before delivery of the root page").to.equal(true));
		cy.contains(".paperless-toolbar .btn-upload", "New Document").next("[data-dms-new-folder]").should("be.visible");
		cy.get(toggle).click();
		cy.get(trail).should("not.exist");
	});

	it("opens real folders in all layouts, uses the displayed document and keeps search inside the selected subtree", () => {
		const f = data();
		enter();
		for (const view of ["Grid View", "List Cards", "Table View"]) {
			expandDesktopSearch();
			cy.get('.view-toggles button[title="' + view + '"]').click();
			focusFolderControl(f.parent_label).type("{enter}", { scrollBehavior: false });
			cy.get(trail).should("contain.text", f.parent_label);
			focusFolderControl(f.child_label);
			folderRow(f.child_label).click({ scrollBehavior: false });
			cy.get(trail).should("contain.text", f.child_label);
			cy.get(trail).find("[data-folder-up]").click();
			cy.get(trail).should("not.contain.text", f.child_label);
			row(f.document_title).click();
			cy.get("#dms-console-revision").should("have.value", f.revision);
			cy.get(".managed-sidebar .btn-close-sidebar").click();
			home();
		}
		row(f.parent_label).click();
		const search = ".paperless-toolbar .search-box input";
		cy.get(search).type(f.outside_title);
		cy.get(".empty-state").should("be.visible");
		cy.get(".paperless-content").should("not.contain.text", f.outside_title);
		cy.get(search).clear().type(f.document_title);
		row(f.document_title).find(".dms-folder-path").should("contain.text", f.parent_label);
		cy.get(search).clear().type(f.child_label);
		expandDesktopSearch();
		cy.get('.paperless-toolbar select[aria-label="Sort"]').select("title_desc");
		cy.get(".categories-dropdown-btn").click();
		cy.contains(".category-filter-item", f.category).click();
		cy.get(".categories-dropdown-btn").click();
		openFolder(f.child_label);
		cy.get(trail).should("contain.text", f.child_label);
		cy.get(search).should("have.value", "");
		row(f.child_title).should("be.visible");
		cy.get('.paperless-toolbar select[aria-label="Sort"]').should("have.value", "title_desc");
		cy.get(".categories-dropdown-btn").should("contain.text", "1");
	});

	it("renders a 2×2 collage in all three layouts and keeps the folder icon after failed previews in either theme", () => {
		const f = data();
		cy.viewport(1280, 900);
		enter();
		for (const theme of ["dark", "light"]) {
			cy.window().then(win => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			for (const view of ["Grid View", "List Cards", "Table View"]) {
				expandDesktopSearch();
				cy.get('.view-toggles button[title="' + view + '"]').click().should("have.class", "active");
				captureFolderCollage(f.parent_label, "folder-collage-" + view + "-" + theme);
			}
		}
		cy.intercept("GET", "**/api/method/dinext_dms.api.read_revision?*representation=thumbnail*", { statusCode: 404 }).as("missingThumbnail");
		checkFolderPage(f.parent, f.parent_label, () => openFolder(f.parent_label));
		home();
		cy.wait("@missingThumbnail");
		for (const view of ["Table View", "List Cards", "Grid View"]) {
			expandDesktopSearch();
			cy.get('.view-toggles button[title="' + view + '"]').click();
			row(f.parent_label).should($row => {
				expect($row.find(".dms-folder-symbol:visible")).to.have.length(1);
				expect($row.find(".dms-folder-collage img")).to.have.length(0);
			});
		}
	});

	it("keeps folder collages and menus usable in compact phone and tablet cards", () => {
		const f = data();
		enter();
		for (const [width, columns] of [[320, 2], [834, 4]]) {
			cy.viewport(width, 844);
			cy.get(".paperless-grid").should(($grid) => {
				const grid = $grid[0];
				const tracks = grid.ownerDocument.defaultView.getComputedStyle(grid).gridTemplateColumns.trim().split(/\s+/);
				expect(tracks).to.have.length(columns);
				const list = grid.closest(".paperless-content");
				expect(list.scrollWidth).to.be.at.most(list.clientWidth + 1);
			});
			for (const theme of ["dark", "light"]) {
				cy.window().then(win => win.frappe.ui.set_theme(theme));
				cy.get("html").should("have.attr", "data-theme", theme);
				captureFolderCollage(f.parent_label, "folder-grid-" + width + "-" + theme);
				folderRow(f.parent_label).should(($row) => {
					const folder = $row[0];
					const collage = folder.querySelector(".dms-folder-collage").getBoundingClientRect();
					const trigger = folder.querySelector("[data-dms-folder-menu]").getBoundingClientRect();
					expect(collage.right <= trigger.left || trigger.right <= collage.left,
						"the folder menu leaves all four thumbnails uncovered").to.equal(true);
				});
				openMenu(f.parent_label);
				cy.focused().trigger("keydown", { key: "Escape" });
				cy.get(menu).should("not.exist");
			}
		}
	});

	it("sorts real folder pages, retries a failed page and discards an old append after leaving the folder", () => {
		const f = data();
		// Drive this test's requests with the Load More button.
		cy.on("window:before:load", win => {
			const Observer = win.IntersectionObserver;
			win.IntersectionObserver = class extends Observer {
				observe(element) {
					if (!element.matches(".paperless-pagination")) super.observe(element);
				}
			};
		});
		cy.viewport(1100, 700);
		enter();
		const goParent = navigate => checkFolderPage(f.parent, f.parent_label, navigate, page => {
			expect(page.items.some(item => item.is_folder && item.folder_id === f.pages),
				"the parent contains the synthetic page folder").to.equal(true);
		});
		const goPages = () => checkFolderPage(f.pages, f.pages_label, () => openFolder(f.pages_label));
		goParent(() => openFolder(f.parent_label));
		goPages();
		const sort = '.paperless-toolbar select[aria-label="Sort"]';
		const titles = "[data-dms-open-folder]";
		for (const [order, first] of [
			["title_desc", "Page 27"], ["title_asc", "Page 00"], ["modified_asc", "Page 00"],
			["modified_desc", "Page 27"], ["creation_desc", "Page 27"], ["document_code_asc", "Page 00"],
		]) {
			expandDesktopSearch();
			cy.get(sort).select(order);
			cy.get(titles).first().should("have.text", first);
		}
		const more = "[data-dms-load-more]";
		let attempts = 0;
		let release;
		const gate = new Cypress.Promise(resolve => { release = resolve; });
		cy.intercept({ method: "GET", pathname: listing }, req => {
			const filters = JSON.parse(req.query.filters);
			if (filters.folder !== f.pages || Number(req.query.start) !== 25) return;
			++attempts;
			if (attempts === 1) {
				req.alias = "failedFolderPage";
				req.reply({ statusCode: 500, body: {} });
			} else if (attempts === 2) {
				req.alias = "retriedFolderPage";
				req.continue();
			} else {
				req.alias = "lateFolderPage";
				req.continue(() => gate);
			}
		});
		cy.get(more).click();
		cy.wait("@failedFolderPage");
		cy.get(".paperless-pagination [role=status]").should("be.visible");
		cy.get(titles).should("have.length", 25);
		cy.get(more).click();
		cy.wait("@retriedFolderPage");
		cy.get(titles).should("have.length", 28).last().should("have.text", "Page 27");

		goParent(() => cy.get(trail + " [data-folder-up]").click());
		goPages();
		cy.get(titles).should("have.length", 25);
		cy.get(more).click();
		cy.get(more).should("have.attr", "aria-busy", "true");
		goParent(() => cy.get(trail + " [data-folder-up]").click());
		row(f.child_label).should("be.visible");
		cy.then(release);
		cy.wait("@lateFolderPage");
		cy.get(trail).should("contain.text", f.parent_label).and("not.contain.text", f.pages_label);
		cy.contains(titles, /^Page 27$/).should("not.exist");
	});

	it("restores the nested folder and card in both directions", () => {
		const f = data();
		const currentFolder = trail + ' [aria-current="page"]';
		const sidebar = ".managed-sidebar";
		const layout = '.view-toggles [title="Table View"]';
		const search = ".paperless-toolbar .search-box input";
		let initialLength, childRevision;
		visitFolderForHistory(f.parent);
		cy.get(currentFolder).should("have.text", f.parent_label);
		expandDesktopSearch();
		cy.get(layout).click().should("have.class", "active");
		searchDeskDocuments(f.child_label);
		row(f.child_label).should("be.visible");
		cy.window().then(win => { initialLength = win.history.length; });

		openFolder(f.child_label);
		cy.get(currentFolder).should("have.text", f.child_label);
		cy.window().then(win => expect(win.history.length).to.equal(initialLength + 1));
		row(f.child_title).click();
		cy.get(sidebar + " .btn-close-sidebar").should("be.visible");
		cy.get("#dms-console-revision").should($select => expect($select.val()).to.be.a("string").and.not.be.empty).invoke("val").then(value => { childRevision = value; });
		cy.location("search").should(search => expect(new URLSearchParams(search).get("document")).to.equal(f.child_document));
		cy.get(sidebar + " .btn-close-sidebar").click();
		cy.get(sidebar).should("not.exist");

		cy.go("back");
		cy.get("#dms-console-revision").should($select => expect($select.val()).to.equal(childRevision));
		cy.go("back");
		cy.get(sidebar).should("not.exist");
		cy.get(currentFolder).should("have.text", f.child_label);
		cy.go("back");
		cy.get(currentFolder).should("have.text", f.parent_label);
		cy.get(layout).should("have.class", "active");
		cy.get(search).should("have.value", f.child_label);

		cy.go("forward");
		cy.get(currentFolder).should("have.text", f.child_label);
		cy.go("forward");
		cy.get("#dms-console-revision").should($select => expect($select.val()).to.equal(childRevision));
		cy.get(currentFolder).should("have.text", f.child_label);
		cy.window().then(win => expect(win.history.length).to.equal(initialLength + 3));
	});

	it("retains an unsaved edit and keeps the Back destination after cancellation", () => {
		const f = data();
		const sidebar = ".managed-sidebar";
		const folderField = ".dms-card-layout [data-fieldname=folder]";
		visitFolderForHistory(f.parent);
		row(f.document_title).click();
		cy.get(sidebar + " [data-action=edit]").click();
		cy.get(folderField).then($field => {
			const tab = $field.closest(".tab-pane").attr("aria-labelledby");
			if (tab) cy.get("#" + CSS.escape(tab)).click();
		});
		cy.get(folderField + " input").should("have.value", f.parent).clear().blur();

		cy.go("back");
		cy.get(".dms-inline-edit-notice").should("be.visible");
		cy.get(folderField + " input").should("have.value", "");
		cy.location("search").should(search => expect(new URLSearchParams(search).get("document")).to.equal(f.document));
		cy.get(sidebar + " [data-action=cancel-edit]").click();
		cy.go("back");
		cy.get(sidebar).should("not.exist");
		cy.get(trail + ' [aria-current="page"]').should("have.text", f.parent_label);
		cy.go("forward");
		cy.get("#dms-console-revision").should("have.value", f.revision);
	});
});
