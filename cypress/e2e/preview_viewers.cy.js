import { loginDeskSession, visitDesk } from "../support/desk";

const sidebar = ".managed-sidebar";
const picker = "#dms-console-revision";
const toolbar = sidebar + " .loan-pdf-toolbar";
const preview = sidebar + " .dms-interactive-preview";
const readRevision = "/api/method/dinext_dms.api.read_revision";

function open(reference) {
	const { query, editor } = Cypress.env("dmsPilotViewers");
	loginDeskSession(editor);
	visitDesk("/app/document-management-console?" + new URLSearchParams({ ...reference, query }));
	cy.get(picker).should("have.value", reference.revision);
}

function screenshot(selector, name) {
	if (Cypress.env("dmsPilotScreenshots")) cy.get(selector).screenshot(name, { disableTimersAndAnimations: false });
}

function useTheme(theme) {
	cy.window().then(win => win.frappe.ui.set_theme(theme));
	cy.get("html").should("have.attr", "data-theme", theme);
}

function waitForModel(selector = preview) {
	cy.get(selector).should("have.attr", "aria-busy", "false");
	return cy.get(selector + " model-viewer").should($model => {
		expect($model[0].loaded, "GLB loaded on WebGL").to.equal(true);
		expect($model[0].clientWidth, "viewer's rendered width").to.be.greaterThan(0);
		expect($model[0].clientHeight, "viewer's rendered height").to.be.greaterThan(0);
	});
}

describe("DXF and GLB previews in the DMS console", () => {
	it("opens the two DXF print sheets in the PDF viewer", () => {
		const { sheets } = Cypress.env("dmsPilotViewers");
		open(sheets);
		useTheme("light");
		cy.get(toolbar).should("be.visible").and("contain.text", "/ 2");
		cy.get(toolbar + " input[type=number]").should("have.value", "1");
		cy.get(toolbar + " .loan-pdf-scale").click();
		cy.get(toolbar + " .loan-pdf-clear").click();
		screenshot(sidebar, "dms-dxf-sheet-one");
		cy.get(toolbar).find("button").eq(1).click();
		cy.get(toolbar + " input[type=number]").should("have.value", "2");
		cy.get(toolbar + " .loan-pdf-scale").click();
		screenshot(sidebar, "dms-dxf-sheet-two");
		cy.get(sidebar + ' a[href*="representation=original"]').should("exist");
	});

	it("shows one DXF model-space page when the print sheets are empty", () => {
		open(Cypress.env("dmsPilotViewers").modelSpace);
		cy.get(toolbar).should("be.visible").and("contain.text", "/ 1");
	});

	it("shows a failed DXF conversion with the original and retry action", () => {
		open(Cypress.env("dmsPilotViewers").failedDrawing);
		cy.get(sidebar + ' [data-preview-status="Failed"]').should("be.visible");
		cy.get(sidebar + ' a[href*="representation=original"]').should("exist");
		cy.get(sidebar + ' button[data-action="retry-processing"]').should("be.enabled");
	});

	it("changes the camera and expands the same interactive GLB model in both Desk themes", () => {
		const { model } = Cypress.env("dmsPilotViewers");
		open({ document: model.document, revision: model.revision });
		useTheme("light");
		let initial;
		waitForModel().then($model => {
			initial = $model[0].getCameraOrbit().theta;
		});
		screenshot(sidebar, "dms-glb-revision");
		waitForModel().shadow().find(".userInput").trigger("keydown", {
			eventConstructor: "KeyboardEvent", key: "ArrowLeft", bubbles: true, cancelable: true,
		});
		waitForModel().should($model => expect($model[0].getCameraOrbit().theta).not.to.equal(initial));
		cy.get(preview + ' button[data-action="expand-preview"]').click();
		waitForModel(".modal.show").should($model => expect($model[0].modelIsVisible).to.equal(true));
		useTheme("dark");
		let expanded;
		waitForModel(".modal.show").then($model => {
			expanded = $model[0].getCameraOrbit().theta;
		});
		waitForModel(".modal.show").shadow().find(".userInput").trigger("keydown", {
			eventConstructor: "KeyboardEvent", key: "ArrowRight", bubbles: true, cancelable: true,
		});
		waitForModel(".modal.show").should($model => expect($model[0].getCameraOrbit().theta).not.to.equal(expanded));
		cy.window().then(win => new Promise(resolve => win.requestAnimationFrame(() => win.requestAnimationFrame(resolve))));
		screenshot(".modal.show .modal-dialog", "dms-glb-expanded-dark");
		cy.get(".modal.show .modal-header button[data-dismiss='modal']").click();
		waitForModel();
	});

	it("releases the expanded GLB when leaving the console during opening", () => {
		const { model } = Cypress.env("dmsPilotViewers");
		open({ document: model.document, revision: model.revision });
		let viewer, consolePage;
		waitForModel().then($model => { viewer = $model[0]; });
		cy.get(preview + ' button[data-action="expand-preview"]').should("be.visible").then($button => {
			const button = $button[0];
			consolePage = button.closest(".page-container");
			button.click();
			return button.ownerDocument.defaultView.frappe.set_route("dinext");
		});
		cy.location("pathname").should("eq", "/app/dinext");
		cy.get("body").should($body => {
			expect($body.find('.modal[aria-busy="false"], .modal-backdrop'), "dialog and backdrop removed").to.have.length(0);
			expect(viewer.isConnected, "model removed").to.equal(false);
			expect(viewer.hasAttribute("src"), "temporary model URL released").to.equal(false);
		});
		cy.go("back");
		cy.location("pathname").should("eq", "/app/document-management-console");
		cy.get(picker).should("have.value", model.revision);
		waitForModel().should($model => {
			expect($model[0].closest(".page-container"), "cached Desk page").to.equal(consolePage);
			expect($model[0], "new viewer instance").not.to.equal(viewer);
		});
	});

	it("aborts the superseded GLB request when switching revisions", () => {
		const { model } = Cypress.env("dmsPilotViewers");
		open({ document: model.document, revision: model.working });
		waitForModel();
		cy.intercept({ method: "GET", pathname: readRevision, query: { revision: model.revision, representation: "inline" } },
			request => request.continue(response => response.setDelay(4000)));
		cy.intercept({ method: "GET", pathname: readRevision, query: { revision: model.working, representation: "inline" } })
			.as("workingModel");
		cy.window().then(win => cy.spy(win, "fetch").as("previewFetch"));
		cy.get(picker).select(model.revision);
		let signal;
		cy.get("@previewFetch").should(spy => {
			const call = spy.getCalls().find(({ args }) => new URL(args[0], "http://localhost").searchParams.get("revision") === model.revision);
			expect(call?.args[1].signal).to.exist;
			signal = call.args[1].signal;
		});
		cy.get(picker).select(model.working);
		cy.wrap(null).should(() => expect(signal.aborted).to.equal(true));
		cy.wait("@workingModel").its("response.statusCode").should("eq", 200);
		waitForModel().should("have.attr", "alt", "support-bracket-working.glb");
	});

	it("keeps original download available when the viewer bundle fails", () => {
		const { model } = Cypress.env("dmsPilotViewers");
		cy.intercept({ method: "GET", pathname: /\/dinext-dms-glb\.bundle\.[^/]+\.js$/ },
			{ forceNetworkError: true }).as("missingViewerBundle");
		// A cached script never reaches the network intercept.
		cy.then(() => Cypress.automation("remote:debugger:protocol", {
			command: "Network.clearBrowserCache", params: {},
		}));
		open({ document: model.document, revision: model.revision });
		cy.wait("@missingViewerBundle").should("have.property", "error");
		cy.get(preview).should("have.attr", "aria-busy", "false");
		cy.get(preview + ' [role="status"]').should("be.visible");
		cy.get(sidebar + ' a[href*="representation=original"]').should("exist");
		cy.get("body").should($body => expect($body.find("#freeze:visible")).to.have.length(0));
	});
});
