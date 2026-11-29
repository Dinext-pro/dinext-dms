(() => {
	const consoleRoute = "/app/document-management-console";
	const aliases = new Set(["/app/documents", "/app/my-documents"]);
	const sidebarSelector = '.standard-sidebar-item .item-anchor[href="/app/my-documents"]';
	let fileLookup;

	function redirectLinkedFile() {
		const path = window.location.pathname;
		const match = /^\/app\/file\/([^/]+)\/?$/.exec(path);
		if (!match || /^new-file(?:-|$)/i.test(match[1])) {
			fileLookup = null;
			return;
		}
		if (fileLookup?.path === path) return;
		let file;
		try {
			file = decodeURIComponent(match[1]);
		} catch {
			return;
		}
		const lookup = { path };
		fileLookup = lookup;
		frappe.call({
			method: "dinext_dms.desk_attachments.resolve_file", args: { file }, type: "GET",
		}).then(({ message: destination }) => {
			if (!destination || fileLookup !== lookup || window.location.pathname !== path) return;
			const params = new URLSearchParams({ document: destination.document });
			if (destination.revision) params.set("revision", destination.revision);
			window.location.replace(consoleRoute + "?" + params);
		}).catch(() => {});
	}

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
		frappe.router.on("change", () => {
			redirectLegacyRoute();
			redirectLinkedFile();
		});
		redirectLinkedFile();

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
