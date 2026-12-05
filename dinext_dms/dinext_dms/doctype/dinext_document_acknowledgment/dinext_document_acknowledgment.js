frappe.ui.form.on("Dinext Document Acknowledgment", {
	onload(frm) {
		if (frm.is_new()) return;
		const params = new URLSearchParams({ document: frm.doc.document, revision: frm.doc.revision });
		window.location.replace("/app/document-management-console?" + params);
	},
});
