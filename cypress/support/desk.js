const author = "dms-editor@example.test";

export function login(user = author) {
	cy.clearAllCookies();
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
