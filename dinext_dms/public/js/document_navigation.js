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
		const match = /^\/app\/(document|dinext-document-revision)\/([^/]+)$/.exec(path);
		if (!match) return;
		let name;
		try {
			name = decodeURIComponent(match[2]);
		} catch {
			return;
		}
		if (match[1] === "dinext-document-revision") {
			if (/^new-dinext-document-revision(?:-|$)/i.test(name)) return window.location.replace(consoleRoute);
			return window.location.replace(consoleRoute + "?" + new URLSearchParams({ revision: name }));
		}
		const params = new URLSearchParams(window.location.search);
		if (/^new-document(?:-|$)/i.test(name)) params.set("create", "native");
		else params.set("document", name);
		window.location.replace(consoleRoute + "?" + params);
	}

	function bindReminderLinks() {
		const eventName = "click.dinextDmsReminder";
		const selector = ".dropdown-notifications a.notification-item[href]";
		$("header").off(eventName, selector).on(eventName, selector, event => {
			const link = event.currentTarget;
			if (event.isDefaultPrevented() || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey
				|| link.target || link.origin !== window.location.origin || link.pathname !== consoleRoute) return;
			const params = new URLSearchParams(link.search);
			if (!params.get("document") || !params.get("revision")) return;
			// Desk's generic link handler drops the query and skips navigation to the current page.
			event.preventDefault();
			event.stopPropagation();
			frappe.router.push_state(link.pathname + link.search + link.hash);
		});
	}

	redirectLegacyRoute();
	$(document).on("toolbar_setup.dinextDmsReminder", bindReminderLinks);
	$(() => {
		bindReminderLinks();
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
