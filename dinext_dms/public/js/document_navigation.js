(() => {
	const consoleRoute = "/app/document-management-console";
	const aliases = new Set(["/app/documents", "/app/my-documents"]);
	const sidebarSelector = '.standard-sidebar-item .item-anchor[href="/app/my-documents"]';

	function redirectLegacyRoute() {
		if (aliases.has(window.location.pathname.replace(/\/$/, ""))) {
			window.location.replace(consoleRoute + window.location.search);
		}
	}

	redirectLegacyRoute();
	$(() => {
		frappe.router.on("change", redirectLegacyRoute);

		function linkToConsole() {
			for (const anchor of document.querySelectorAll(sidebarSelector)) {
				anchor.setAttribute("href", consoleRoute);
			}
		}

		linkToConsole();
		// Desk rebuilds its sidebar when workspaces are loaded or reordered.
		new MutationObserver(linkToConsole).observe(document.body, {
			childList: true,
			subtree: true,
		});
	});
})();
