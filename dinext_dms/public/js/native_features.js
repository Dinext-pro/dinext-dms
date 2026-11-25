(() => {
	frappe.provide("frappe.dinext_dms");

	function checkBox(labelText) {
		const label = document.createElement("label");
		label.className = "checkbox";
		const input = document.createElement("input");
		input.type = "checkbox";
		label.append(input, " ", labelText);
		return { label, input };
	}

	function createTools({ request, showDialog, settings, documents, selectDocument, refresh, manageShares }) {
		const zip = (method, args) => request("portability", method, args, "POST");
		const lifecycle = async (method, name) => {
			await request("trash", method, { document: name }, "POST");
			await refresh();
		};

		async function openChat(documentName, revision, filters) {
			const result = await request("chat", "open_session", { document: documentName, revision, filters }, "POST");
			await frappe.set_route(...result.route);
		}

		async function exportZip(selection) {
			const result = await zip("export_package", { selection });
			const url = new URL(result.download_url, window.location.origin);
			if (url.origin !== window.location.origin) throw new Error("Invalid download URL");
			window.location.assign(url.href);
		}

		function chooseExport() {
			const candidates = documents().filter((row) => row.sealed);
			const chosen = [];
			const dialog = showDialog(__("Export ZIP"), [
				{ fieldtype: "HTML", fieldname: "entries" },
			], __("Export ZIP"), async () => {
				const selected = chosen.filter((row) => row.input.checked).map(({ name, revision }) => ({ document: name, revision }));
				if (!selected.length) {
					frappe.msgprint(__("Select at least one document."));
					return false;
				}
				await exportZip(selected);
			});
			const list = dialog.fields_dict.entries.$wrapper.get(0);
			if (!candidates.length) list.textContent = __("No effective documents to export.");
			for (const row of candidates) {
				const control = checkBox(row.document_name);
				chosen.push({ name: row.name, revision: row.revision, input: control.input });
				list.append(control.label);
			}
			dialog.show();
		}

		function mapPackage(archive) {
			const entries = [];
			const operationKey = crypto.randomUUID();
			const options = settings();
			const dialog = showDialog(__("Map ZIP documents"), [
				{ fieldtype: "Select", fieldname: "category", label: __("Category"),
					options: ["", ...options.categories.map(({ name }) => name)] },
				{ fieldtype: "Select", fieldname: "company", label: __("Company"),
					options: ["", ...options.companies] },
				{ fieldtype: "Select", fieldname: "primary_doctype", label: __("Primary Context Type"),
					options: ["", ...options.target_types] },
				{ fieldtype: "Dynamic Link", fieldname: "primary_name", label: __("Primary Context"),
					options: "primary_doctype", depends_on: "eval:doc.primary_doctype" },
				{ fieldtype: "HTML", fieldname: "entries" },
			], __("Import Selected Versions"), async (values) => {
				const mappings = entries.map((row) => {
					const target = row.target.value.trim();
					return {
						document: row.source, version: row.version.value,
						...(target ? { target } : {
							category: values.category, company: values.company,
							primary_doctype: values.primary_doctype, primary_name: values.primary_name,
						}),
					};
				});
				if (!mappings.length || mappings.some((row) => !row.version || (!row.target && (!row.category || !row.company)))) {
					frappe.msgprint(__("Select a version and destination for each imported document."));
					return false;
				}
				const result = await zip("confirm_import", { package_id: archive.package_id, mappings, operation_key: operationKey });
				frappe.show_alert({ message: __("Document drafts imported"), indicator: "green" });
				await refresh();
				const first = result.documents?.[0];
				if (first?.document && first.revision) {
					await selectDocument({ name: first.document }, first.revision);
				}
			});
			const list = dialog.fields_dict.entries.$wrapper.get(0);
			for (const source of archive.documents) {
				const row = document.createElement("div");
				row.className = "form-group";
				const label = document.createElement("label");
				label.textContent = source.title || source.document;
				const version = document.createElement("select");
				version.className = "form-control";
				version.setAttribute("aria-label", __("Revision"));
				version.add(new Option(__("Select a version"), ""));
				for (const item of source.versions) {
					version.add(new Option(`${item.version} · ${item.filename}`, item.version));
				}
				const target = document.createElement("input");
				target.className = "form-control";
				target.placeholder = __("Existing document ID (optional)");
				target.setAttribute("aria-label", target.placeholder);
				row.append(label, version, target);
				list.append(row);
				entries.push({ source: source.document, version, target });
			}
			dialog.show();
		}

		function importZip() {
			const dialog = showDialog(__("Import ZIP"), [{ fieldtype: "HTML", fieldname: "input" }],
				__("Preview ZIP"), async () => {
					if (!file.files[0]) {
						frappe.msgprint(__("Select a ZIP archive."));
						return false;
					}
					const body = new FormData();
					body.set("file", file.files[0]);
					const response = await fetch("/api/method/dinext_dms.portability.preview_import", {
						method: "POST", headers: { "X-Frappe-CSRF-Token": frappe.csrf_token }, body,
					});
					if (!response.ok) throw new Error("Invalid archive");
					mapPackage((await response.json()).message);
				});
			const file = document.createElement("input");
			file.type = "file";
			file.accept = ".zip,application/zip";
			file.className = "form-control";
			file.setAttribute("aria-label", __("ZIP archive"));
			dialog.fields_dict.input.$wrapper.get(0).append(file);
			dialog.show();
		}

		function trashActions(row) {
			const dialog = showDialog(__("Trash"), [{ fieldtype: "HTML", fieldname: "title" }],
				__("Restore"), () => lifecycle("restore", row.name));
			dialog.fields_dict.title.$wrapper.get(0).textContent = row.document_name;
			if (row.can_purge) {
				dialog.set_secondary_action_label(__("Delete permanently"));
				dialog.set_secondary_action(() => {
					frappe.confirm(__("Permanently remove this draft?"), async () => {
						await lifecycle("purge", row.name);
						dialog.hide();
					});
				});
			}
			dialog.show();
		}

		function moveToTrash(name) {
			frappe.confirm(__("Move this document to trash?"), async () => {
				await lifecycle("move_to_trash", name);
				await selectDocument(null);
			});
		}

		return { openChat, exportZip, chooseExport, importZip, trashActions, moveToTrash, manageShares };
	}

	frappe.dinext_dms.documentTools = createTools;
})();
