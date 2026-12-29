const fields = ["read_roles", "read_departments", "full_roles", "full_departments"];

export const subjectPicker = (scope, field) => scope + ' .frappe-control[data-fieldname="' + field + '"]:visible';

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
}

export function chooseSubject(scope, field, search, name = search, keyboard = false) {
	const picker = subjectPicker(scope, field);
	cy.get(picker).find("input").click("right").clear().type(search);
	const suggestion = cy.contains(picker + " .awesomplete li", name).should("be.visible");
	if (keyboard) cy.get(picker).find("input").type("{enter}");
	else suggestion.click();
	cy.contains(picker + " .tb-selected-value", name).should("be.visible");
}
