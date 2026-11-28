import { login, visitDesk } from "../support/desk";

const fixture = Cypress.env("dmsSidebarHeader");
const consolePath = "/app/document-management-console";
const sidebar = ".managed-sidebar";
const header = sidebar + " .sidebar-header";
const select = "#dms-console-revision";
const close = ".btn-close-sidebar";
const copyId = ".dms-copy-revision-id";
const full = ".dms-revision-full";
const compact = ".dms-revision-compact";
const readRevision = "/api/method/dinext_dms.api.read_revision";

function openDocument(document) {
	visitDesk(consolePath + "?" + new URLSearchParams({ document }));
}

function checkHeader(title) {
	cy.get(header).should(($header) => {
		const heading = $header.find("h4")[0];
		const picker = $header.find(".dms-revision-picker")[0];
		const button = $header.find(close)[0];
		const copy = $header.find(copyId)[0];
		expect(heading.textContent.trim()).to.equal(title);
		expect(picker, "revision picker in the header").to.exist;
		expect(copy, "copy button next to the revision picker").to.exist;
		expect(copy.innerText.trim(), "icon without a visible label").to.equal("");
		expect(copy.getAttribute("aria-label")).to.equal(copy.title);
		expect($header[0].innerText).not.to.include($header.find(select).val());
		const [name, revision, copyButton, closeButton] = [heading, picker, copy, button]
			.map((element) => element.getBoundingClientRect());
		const center = (box) => box.top + box.height / 2;
		expect(center(revision)).to.be.closeTo(center(name), 1);
		expect(center(closeButton)).to.be.closeTo(center(name), 1);
		expect(name.right).to.be.at.most(revision.left);
		expect(center(copyButton)).to.be.closeTo(center(name), 1);
		expect(revision.right).to.be.at.most(copyButton.left);
		expect(copyButton.right).to.be.at.most(closeButton.left);
		const hit = copy.ownerDocument.elementFromPoint(copyButton.left + copyButton.width / 2, center(copyButton));
		expect(copy.contains(hit), "copy control can receive a pointer click").to.equal(true);
		expect(closeButton.right).to.be.at.most($header[0].getBoundingClientRect().right);
	});
	cy.get(sidebar).find(select).should("have.length", 1);
}

function checkClipboard(id) {
	let pasted, previousFocus;
	cy.get(".paperless-toolbar .search-box input").then(($input) => {
		const input = $input[0];
		previousFocus = input.ownerDocument.activeElement;
		input.focus();
		input.addEventListener("paste", (event) => {
			event.preventDefault();
			pasted = event.clipboardData.getData("text/plain");
		}, { once: true });
	});
	pressKey("v", "KeyV", 86, { modifiers: 2, commands: ["Paste"] });
	cy.wrap(null).should(() => expect(pasted, "pasted revision ID").to.equal(id));
	cy.then(() => previousFocus?.focus());
}

function pressKey(key, code, keyCode, options = {}) {
	for (const type of ["keyDown", "keyUp"]) {
		cy.then(() => Cypress.automation("remote:debugger:protocol", {
			command: "Input.dispatchKeyEvent",
			params: { type, key, code, windowsVirtualKeyCode: keyCode, ...(type === "keyDown" ? options : {}) },
		}));
	}
}

describe("Compact DMS sidebar header", () => {
	it("keeps the full English caption in a wide header and updates the preview and actions", () => {
		cy.viewport(1280, 880);
		login();
		cy.intercept({
			method: "GET",
			pathname: readRevision,
			query: { revision: fixture.working, representation: "preview" },
		}).as("workingPreview");
		cy.intercept({
			method: "GET",
			pathname: readRevision,
			query: { revision: fixture.effective, representation: "preview" },
		}).as("effectivePreview");
		openDocument(fixture.shortDocument);
		cy.wait("@effectivePreview").its("response.statusCode").should("eq", 200);

		checkHeader(fixture.shortTitle);
		cy.get(select).should("have.attr", "aria-label", "Revision").and("have.value", fixture.effective);
		cy.get(header).find(close).should("have.attr", "aria-label", "Close");
		cy.get(header).find(full).should("be.visible").and("have.text", "Revision 1 · Registered · Effective Revision");
		cy.get(select).find("option").then(($options) => {
			expect([...$options].map((option) => option.textContent.trim())).to.have.members([
				"Revision 1 · Registered · Effective Revision", "Revision 2 · Draft · Working Revision",
			]);
		});
		cy.get(sidebar).find("[data-action=register]").should("not.exist");
		cy.get(select).select(fixture.working);
		cy.wait("@workingPreview").its("response.statusCode").should("eq", 200);
		cy.get(select).should("have.value", fixture.working);
		cy.get(sidebar).find("[data-action=register]").should("be.visible");
		cy.get(sidebar).find("a[aria-label='Download Original File']").should(($link) => {
			expect(new URL($link[0].href).searchParams.get("revision")).to.equal(fixture.working);
		});
		cy.get(header).find(full).should("have.text", "Revision 2 · Draft · Working Revision");
		cy.get(header).find(copyId).should("have.attr", "title", "Copy revision ID");
		cy.get(header).find(copyId).click();
		checkClipboard(fixture.working);

		for (const theme of ["light", "dark"]) {
			cy.window().then((win) => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			checkHeader(fixture.shortTitle);
			cy.get(header).screenshot(`sidebar-header-${theme}`, { disableTimersAndAnimations: false });
		}
		cy.get(select).select(fixture.effective);
		cy.wait("@effectivePreview").its("response.statusCode").should("eq", 200);
		cy.get(sidebar).find("[data-action=register]").should("not.exist");
		cy.get(select).focus();
		cy.focused().should("have.id", select.slice(1));
		pressKey("Tab", "Tab", 9);
		cy.focused().should("have.class", copyId.slice(1));
		pressKey("Enter", "Enter", 13, { text: "\r" });
		checkClipboard(fixture.effective);
		pressKey("Tab", "Tab", 9);
		cy.focused().should("have.class", close.slice(1));
		pressKey(" ", "Space", 32);
		cy.get(sidebar).should("not.exist");
	});

	it("keeps one line and full Russian options on narrow panels", () => {
		cy.viewport(390, 844);
		login(fixture.russianUser);
		openDocument(fixture.shortDocument);
		checkHeader(fixture.shortTitle);
		cy.get(select).should("have.attr", "aria-label", "Редакция");
		cy.get(header).find(compact).should("be.visible").and("have.text", "Ред. 1");
		cy.get(header).find(full).should("not.be.visible");
		cy.get(select).find("option").then(($options) => {
			expect([...$options].map((option) => option.textContent.trim())).to.have.members([
				"Редакция 1 · Зарегистрирована · Действующая редакция", "Редакция 2 · Черновик · Рабочая редакция",
			]);
		});
		cy.get(select).select(fixture.working);
		cy.get(header).find(compact).should("have.text", "Ред. 2");
		cy.get(header).find(copyId).should("have.attr", "title", "Скопировать ID редакции");
		cy.get(header).find(copyId).click();
		checkClipboard(fixture.working);
		cy.get(header).find(close).should("have.attr", "aria-label", "Закрыть").click();

		openDocument(fixture.longDocument);
		for (const width of [390, 320]) {
			cy.viewport(width, 844);
			checkHeader(fixture.longTitle);
			cy.get(header).find("h4").should(($title) => {
				expect($title.css("text-overflow")).to.equal("ellipsis");
				expect($title[0].scrollWidth).to.be.greaterThan($title[0].clientWidth);
				expect($title[0].title).to.equal(fixture.longTitle);
			});
			cy.get(header).find(compact).should("be.visible").and("have.text", "Ред. 1");
			cy.get(sidebar).find(".sidebar-body").should("contain.text", "Предпросмотр PDF недоступен.");
			cy.document().its("documentElement.scrollWidth").should("be.at.most", width);
		}
		cy.screenshot("sidebar-header-mobile-ru", { capture: "viewport", disableTimersAndAnimations: false });
		cy.get(header).find(close).should("be.visible").click();
		cy.get(sidebar).should("not.exist");
	});
});
