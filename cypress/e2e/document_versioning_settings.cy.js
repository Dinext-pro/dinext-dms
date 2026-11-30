import { loginDeskSession, visitDesk } from "../support/desk";

const doctype = "Document Management Settings";
const route = "/app/document-management-settings";
const rules = "custom_dinext_field_version_rules";
const table = '[data-fieldname="' + rules + '"]';

function settingsForm() {
	return cy.window().should((win) => expect(win.cur_frm?.doctype).to.equal(doctype));
}

describe("Document Management Settings field versioning", () => {
	let change;

	afterEach(() => {
		if (!change?.needsRestore) return;
		const { previous, mode } = change;
		change = null;
		visitDesk(route);
		settingsForm().then(async (win) => {
			const form = win.cur_frm;
			const row = (form.doc[rules] || []).find(rule => rule.fieldname === "description");
			if (!row || row.mode !== mode || (previous && row.name !== previous.name)) return;
			if (previous) {
				await win.frappe.model.set_value(row.doctype, row.name, "mode", previous.mode);
			} else {
				win.frappe.model.clear_doc(row.doctype, row.name);
				form.dirty();
				form.refresh_field(rules);
			}
			await form.save();
			await form.reload_doc();
		});
		settingsForm().should((win) => {
			const restored = (win.cur_frm.doc[rules] || []).find(rule => rule.fieldname === "description");
			expect(restored?.mode).to.equal(previous?.mode);
		});
	});

	it("saves the Description versioning mode from the settings grid", () => {
		loginDeskSession("Administrator");
		cy.intercept("POST", "**/api/method/frappe.desk.form.save.savedocs*").as("saveSettings");
		visitDesk(route);
		settingsForm().should(win => {
			const fields = win.cur_frm.fields_dict[rules].grid.docfields;
			const options = fields.find(df => df.fieldname === "fieldname")?.options;
			expect(options).to.deep.include({ value: "description", label: "Description" });
			expect(options).to.deep.include({ value: "*", label: "All Other Fields" });
		});
		cy.get(table).contains("All Other Fields").should("be.visible");
		settingsForm().then((win) => {
			const rows = win.cur_frm.doc[rules] || [];
			const previous = rows.find(rule => rule.fieldname === "description");
			change = {
				previous: previous && { name: previous.name, mode: previous.mode },
				mode: previous?.mode === "Current Revision" ? "New Revision" : "Current Revision",
			};
			if (!previous) cy.get(table).contains("button", "Add Row").click();
			const rowIndex = previous ? previous.idx : rows.length + 1;
			cy.get(table + ' .grid-row[data-idx="' + rowIndex + '"] .btn-open-row').click();
		});
		settingsForm().should(win => {
			const field = win.cur_frm.cur_grid?.grid_form.fields_dict.fieldname;
			expect(field?.$wrapper.is(":visible")).to.equal(true);
			expect(field.df.options).to.deep.include({ value: "description", label: "Description" });
			expect(field.df.options.some(option => option.value === "title")).to.equal(false);
		});
		settingsForm().then(async win => {
			const form = win.cur_frm;
			const fields = form.cur_grid.grid_form.fields_dict;
			await fields.fieldname.set_value("description");
			await fields.mode.set_value(change.mode);
			change.needsRestore = true;
			await form.save();
		});
		cy.wait("@saveSettings").its("response.statusCode").should("eq", 200);
		settingsForm().then(win => win.cur_frm.reload_doc());
		settingsForm().should((win) => {
			const saved = win.cur_frm.doc[rules].filter(rule => rule.fieldname === "description");
			expect(saved).to.have.length(1);
			expect(saved[0].mode).to.equal(change.mode);
		});
	});
});
