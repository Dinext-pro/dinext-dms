(() => {
	frappe.provide("frappe.dinext_dms");
	if (frappe.dinext_dms.relatedDocumentsForms) return;
	frappe.dinext_dms.relatedDocumentsForms = true;
	const lookups = new WeakMap();

	for (const doctype of ["Project", "Project Portfolio", "Task", "Issue"]) {
		frappe.ui.form.on(doctype, {
			refresh(frm) {
				const previous = lookups.get(frm);
				const lookup = {};
				lookups.set(frm, lookup);
				const name = frm.docname;
				const title = __("Documents");
				const group = __("View");
				if (previous?.button && frm.custom_buttons[title] === previous.button) {
					frm.remove_custom_button(title, group);
				}
				if (frm.is_new()) return;
				const args = { target_doctype: frm.doctype, target_name: name };
				frappe.call({ method: "dinext_dms.console.has_related_documents", args, type: "GET" })
					.then(({ message }) => {
						if (!message || lookups.get(frm) !== lookup || window.cur_frm !== frm || frm.docname !== name) return;
						lookup.button = frm.add_custom_button(title, () => {
							frappe.router.push_state("/app/document-management-console?" + new URLSearchParams(args));
						}, group);
					});
			},
		});
	}
})();
