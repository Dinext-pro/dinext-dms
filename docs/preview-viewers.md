# DMS preview handlers

The managed upload flow reads `dinext_dms_preview_handlers` from the hooks of installed Frappe apps. The new extension is available after the app is installed and the site cache is refreshed.

```python
# engineering_docs/hooks.py
dinext_dms_preview_handlers = ["engineering_docs.preview.drawing_handler"]
```

Each dotted path names a factory that returns one `dinext_dms.preview_handlers.PreviewHandler`. Use a lowercase extension with a leading dot. The validator receives the uploaded bytes and raises a Frappe validation error to reject the file. An extension claimed by more than one handler becomes unavailable. DMS reserves its existing office, image, PDF and text formats.

For a PDF preview, set `mode="pdf"` and provide `convert(content: bytes) -> bytes`. The DMS worker calls it and stores the resulting PDF with the source revision. Keep conversion bounded and handle format errors with `ValueError`, `RuntimeError` or a Frappe validation error.

For an interactive preview, set `mode="inline"`, `mime_type`, `viewer` and `bundle`. Give the viewer an app-qualified identifier and name a Frappe JS bundle shipped by that app. The console loads the bundle and fetches the revision through its protected endpoint. Register a mount function under the declared identifier in `frappe.document_management.preview_viewers`. The function receives `{ container, file, filename, signal }`, where `file` is the original Blob and `signal` is an AbortSignal. Return a cleanup function, or a Promise of one, to remove rendered content and release viewer resources. Observe the signal if initialization is asynchronous.

The DMS app registers its DXF converter and GLB viewer through this contract.
