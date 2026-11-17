(() => {
	const doctypes = ["Project", "Task", "Contract", "CRM Deal"];
	for (const doctype of doctypes) {
		frappe.ui.form.on(doctype, {
			async refresh(frm) {
				const field = frm.fields_dict.custom_dinext_documents_content;
				if (!field || frm.is_new()) return;
				const identity = frm.doc.name;
				const wrapper = field.$wrapper.get(0);
				wrapper.textContent = __("Loading…");
				const { message } = await frappe.call({
					method: "dinext_dms.api.list_documents",
					type: "GET",
					args: { target_doctype: doctype, target_name: identity },
				});
				if (frm.doc.name !== identity) return;
				if (!message?.items?.length) {
					wrapper.textContent = __("No documents found.");
					return;
				}
				const items = document.createElement("ul");
				for (const row of message.items) {
					const item = document.createElement("li");
					const link = document.createElement("a");
					link.href = "/app/dinext-document-revision/" + encodeURIComponent(row.name);
					link.textContent = row.title + " · " + __("Revision {0}", [row.number]);
					item.append(link);
					items.append(item);
				}
				wrapper.replaceChildren(items);
			},
		});
	}
})();
