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
