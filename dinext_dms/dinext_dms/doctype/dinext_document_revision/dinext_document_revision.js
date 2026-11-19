frappe.ui.form.on("Dinext Document Revision", {
	refresh(frm) {
		if (frm.is_new()) return;
		const url = "/api/method/dinext_dms.api.read_revision?revision=" + encodeURIComponent(frm.doc.name);
		frm.add_custom_button(__("Download Original"), () => { window.location.href = url; });
		frm.add_custom_button(__("Preview PDF"), () => window.open(url + "&representation=preview", "_blank", "noopener"));
		frm.add_custom_button(__("Document"), () => {
			window.location.assign("/app/document-management-console?" + new URLSearchParams({ document: frm.doc.document }));
		});
	},
});
