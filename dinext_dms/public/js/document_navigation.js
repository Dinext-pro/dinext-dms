(() => {
	const consoleRoute = "/app/document-management-console";
	const aliases = new Set(["/app/documents", "/app/my-documents"]);
	const sidebarSelector = '.standard-sidebar-item .item-anchor[href="/app/my-documents"]';

	function redirectLegacyRoute() {
		const path = window.location.pathname.replace(/\/$/, "");
		if (aliases.has(path)) return window.location.replace(consoleRoute + window.location.search);
		const match = /^\/app\/document\/([^/]+)$/.exec(path);
		if (!match) return;
		const params = new URLSearchParams(window.location.search);
		let name;
		try {
			name = decodeURIComponent(match[1]);
		} catch {
			return;
		}
		if (/^new-document(?:-|$)/i.test(name)) params.set("create", "native");
		else params.set("document", name);
		window.location.replace(consoleRoute + "?" + params);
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
