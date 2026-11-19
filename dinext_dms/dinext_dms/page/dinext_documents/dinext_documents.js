frappe.pages["dinext-documents"].on_page_show = () => {
	const name = frappe.get_route().slice(1).join("/");
	const path = "/app/document-management-console";
	window.location.replace(name ? path + "?" + new URLSearchParams({ document: name }) : path);
};
