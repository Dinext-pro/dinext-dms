(() => {
	frappe.provide("frappe.dinext_dms");

	async function downloadLinkedFile(value, maxSize, signal) {
		const url = new URL(value);
		if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) {
			throw new Error();
		}
		const name = decodeURIComponent(url.pathname.split("/").pop()).replace(/[<>\\/]/g, "_");
		if (!name) throw new Error();

		const response = await fetch(url, {
			signal, credentials: "omit", redirect: "error", referrerPolicy: "no-referrer",
		});
		if (!response.ok || !response.body) throw new Error();
		const reader = response.body.getReader();
		const parts = [];
		let size = 0;
		while (true) {
			const { value: part, done } = await reader.read();
			if (done) break;
			size += part.byteLength;
			if (size > maxSize) {
				await reader.cancel();
				throw new Error();
			}
			parts.push(part);
		}
		if (!size) throw new Error();
		return new File(parts, name, { type: response.headers.get("Content-Type") || "" });
	}

	function showLinkDialog(uploader, maxSize) {
		let pending;
		const dialog = new frappe.ui.Dialog({
			title: __("Link"),
			fields: [{ fieldtype: "Data", fieldname: "file_url", label: __("File URL"), reqd: 1 }],
			primary_action_label: __("Add"),
			primary_action: async ({ file_url }) => {
				if (pending) return;
				const controller = new AbortController();
				pending = controller;
				const timeout = setTimeout(() => controller.abort(), 30000);
				dialog.get_primary_btn().prop("disabled", true);
				try {
					const file = await downloadLinkedFile(file_url, maxSize, controller.signal);
					if (!dialog.display) return;
					uploader.add_files([file]);
					dialog.hide();
				} catch {
					if (dialog.display) {
						frappe.show_alert({
							message: __("Could not download the file. Use a direct link with a file name and check the upload size limit."),
							indicator: "red",
						});
					}
				} finally {
					clearTimeout(timeout);
					pending = null;
					dialog.get_primary_btn().prop("disabled", false);
				}
			},
			on_hide: () => pending?.abort(),
		});
		dialog.$wrapper.one("hidden.bs.modal", () => dialog.$wrapper.remove());
		dialog.show();
	}

	let pickerOpen = false;
	async function pickFiles({ restrictions, multiple = false, camera = true, title, action }) {
		await frappe.require("file_uploader.bundle.js");
		if (pickerOpen) return [];
		return new Promise((resolve) => {
			let picked = [];
			// Keep the browser File for the domain action that checks access and saves it.
			class FilePicker extends frappe.ui.FileUploader {
				static UploadOptions = [{
					label: __("Link"),
					icon: '<circle cx="15" cy="15" r="15" fill="var(--subtle-fg)"></circle>' +
						'<use href="#icon-external-link" x="8" y="8" width="14" height="14"></use>',
					action: ({ uploader }) => showLinkDialog(uploader, restrictions.max_file_size),
				}];

				upload_files() {
					if (!this.uploader.files.length) {
						frappe.msgprint(__("Please select a file first."));
						return;
					}
					picked = this.uploader.files.map(({ file_obj }) => file_obj);
					this.dialog.hide();
				}
			}

			const picker = new FilePicker({
				dialog_title: title, allow_multiple: multiple, allow_take_photo: camera,
				allow_web_link: false, disable_file_browser: true, allow_google_drive: false,
				allow_toggle_private: false, allow_toggle_optimize: false,
				// Frappe compares the file size with a strict less-than in the picker.
				restrictions: { ...restrictions, max_file_size: restrictions.max_file_size + 1 },
			});
			pickerOpen = true;
			picker.dialog.on_hide = () => { pickerOpen = false; };
			picker.dialog.get_secondary_btn().hide();
			if (action) picker.dialog.set_primary_action(action, () => picker.upload_files());
			picker.dialog.$wrapper.one("hidden.bs.modal", () => resolve(picked));
		});
	}

	frappe.dinext_dms.pickFiles = pickFiles;
})();
