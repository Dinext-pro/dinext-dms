const fields = ["read_roles", "read_departments", "full_roles", "full_departments"];

export const subjectPicker = (scope, field) => scope + ' .frappe-control[data-fieldname="' + field + '"]:visible';

export function setDeskTheme(theme) {
	cy.window().then(win => {
		win.document.documentElement.setAttribute("data-theme-mode", theme);
		win.frappe.ui.set_theme(theme);
	});
	cy.get("html").should("have.attr", "data-theme", theme);
}

export function checkSubjectPickers(scope) {
	for (const field of fields) {
		cy.get(subjectPicker(scope, field)).should($field => {
			const host = $field.find(".control-input")[0].getBoundingClientRect();
			const input = $field.find("input")[0];
			const bounds = input.getBoundingClientRect();
			expect(bounds.width, field + " input fills the available width").to.be.at.least(host.width * 0.85);
			expect(bounds.width, field + " input has a usable width").to.be.greaterThan(100);
			expect(bounds.right).to.be.at.most(input.ownerDocument.documentElement.clientWidth);
			expect(input.placeholder).not.to.be.empty;
		});
	}
	cy.get(scope).find('.frappe-control[data-fieldtype="DMSAccessSubjects"]:visible input').should($inputs => {
		if ($inputs[0].ownerDocument.documentElement.clientWidth >= 576) return;
		const edges = $inputs.toArray().map(input => {
			const { left, right } = input.getBoundingClientRect();
			return [Math.round(left), Math.round(right)];
		});
		expect(edges, "all mobile pickers align on both edges").to.deep.equal(Array(fields.length).fill(edges[0]));
	});
}

export function chooseSubject(scope, field, search, name = search, keyboard = false) {
	const picker = subjectPicker(scope, field);
	cy.get(picker).find("input").click("right").clear().type(search);
	const suggestion = cy.contains(picker + " .awesomplete li", name).should("be.visible");
	if (keyboard) cy.get(picker).find("input").type("{enter}");
	else suggestion.click();
	cy.contains(picker + " .tb-selected-value", name).should("be.visible");
}
