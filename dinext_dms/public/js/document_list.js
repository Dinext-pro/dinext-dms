(() => {
	const settings = frappe.listview_settings.Document ||= {};
	const standalone = settings.onload;
	settings.onload = function (list) {
		standalone?.call(this, list);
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
		if (admin || frappe.user.has_role("Dinext DMS Editor") && frappe.model.can_create("Document")) {
			list.page.add_inner_button(__("New DMS Document"), async () => {
				await frappe.require("/assets/dinext_dms/js/document_card.js");
				await frappe.dinext_dms.documentCard.createFromDesk();
			});
		}
	};
})();
