import { ModelViewerElement } from "@google/model-viewer";

// Every rendered revision has its own temporary Blob URL.
ModelViewerElement.modelCacheSize = 0;

async function mountGLB({ container, file, filename, signal }) {
	if (file.type !== "model/gltf-binary") throw new Error("Unexpected GLB response type");
	const model = document.createElement("model-viewer");
	const url = URL.createObjectURL(file);
	model.setAttribute("alt", filename);
	model.setAttribute("camera-controls", "");
	model.setAttribute("loading", "eager");
	model.setAttribute("interaction-prompt", "none");

	function dispose() {
		model.removeAttribute("src");
		model.remove();
		URL.revokeObjectURL(url);
	}

	try {
		await new Promise((resolve, reject) => {
			function finish(error) {
				signal.removeEventListener("abort", aborted);
				model.removeEventListener("load", loaded);
				model.removeEventListener("error", failed);
				if (error) reject(error);
				else resolve();
			}
			const loaded = () => finish();
			const failed = () => finish(new Error("GLB rendering failed"));
			const aborted = () => finish(signal.reason);
			signal.addEventListener("abort", aborted, { once: true });
			model.addEventListener("load", loaded, { once: true });
			model.addEventListener("error", failed, { once: true });
			if (signal.aborted) {
				aborted();
				return;
			}
			container.append(model);
			model.setAttribute("src", url);
		});
	} catch (error) {
		dispose();
		throw error;
	}
	return dispose;
}

frappe.provide("frappe.document_management.preview_viewers");
frappe.document_management.preview_viewers["dinext_dms.glb"] = mountGLB;
