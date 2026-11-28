const author = Cypress.env("dmsActor") || "dms-editor@example.test";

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

export function expandDesktopSearch() {
	cy.get(".paperless-toolbar .search-box input").focus();
	return cy.get(".paperless-toolbar").should("have.attr", "data-dms-search-open", "true");
}

export function selectDeskLink(selector, value) {
	cy.get(selector).find("input").clear().type(value, { parseSpecialCharSequences: false });
	return cy.get(selector).find(".awesomplete [role='option']")
		.filter((_, option) => option.ownerDocument.defaultView.$(option).data("item.autocomplete")?.value === value)
		.first().click();
}
