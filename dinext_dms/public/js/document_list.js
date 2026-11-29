(() => {
	const settings = frappe.listview_settings.Document ||= {};
	const standalone = settings.onload;
	async function openUpload(mode) {
		await frappe.require("/assets/dinext_dms/js/document_card.js");
		frappe.dinext_dms.documentCard.createFromDesk(mode);
	}

	settings.onload = function (list) {
		const canCreate = frappe.model.can_create("Document");
		if (canCreate) {
			// Desk keeps the first inner button and mobile menu item for a label.
			list.page.add_inner_button(__("Quick Upload"), () => openUpload("native"));
			standalone?.call(this, list);
		}
		const roles = ["Reader", "Editor", "Registrar", "Approver", "Acknowledger"];
		const admin = frappe.session.user === "Administrator";
		if (!admin && !roles.some((role) => frappe.user.has_role("Dinext DMS " + role))) return;

		list.method = "dinext_dms.document_desk.get_list";
		const prepare = list.prepare_data.bind(list);
		list.prepare_data = (response) => {
			list.total_count = response.message.total;
			prepare(response);
		};
		list.get_count_str = async () => __("{0} of {1}", [
			format_number(list.data.length), format_number(list.total_count || 0),
		]);
		if (canCreate && (admin || frappe.user.has_role("Dinext DMS Editor"))) {
			list.page.add_inner_button(__("New DMS Document"), () => openUpload());
		}
	};
})();
