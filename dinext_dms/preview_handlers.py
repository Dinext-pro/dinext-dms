"""Viewer and conversion handlers contributed by installed Frappe applications."""

import json
import re
from base64 import b64decode
from collections.abc import Callable
from dataclasses import dataclass
from struct import error as StructError
from struct import unpack_from
from typing import Literal

import frappe
from frappe import _

BUILTIN_EXTENSIONS = frozenset({
    ".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".docx", ".xlsx", ".pptx", ".txt",
})
HOOK = "dinext_dms_preview_handlers"
_EXTENSION = re.compile(r"\.[a-z0-9]{1,16}")
_BUNDLE = re.compile(r"[A-Za-z0-9_-]+\.bundle\.js")
_VIEWER = re.compile(r"[A-Za-z0-9_.-]+")
_MIME_TYPE = re.compile(r"[a-z]+/[a-z0-9+.-]+")
_DXF_SECTION = re.compile(rb"^\s*(?:999[ \t]*\r?\n[^\r\n]*\r?\n\s*)*0[ \t]*\r?\n\s*SECTION\s", re.ASCII)
_GLB_DECODER_EXTENSIONS = {"KHR_draco_mesh_compression", "KHR_texture_basisu", "EXT_meshopt_compression"}


@dataclass(frozen=True)
class PreviewHandler:
    extension: str
    validate: Callable[[bytes], None]
    mode: Literal["pdf", "inline"]
    convert: Callable[[bytes], bytes] | None = None
    mime_type: str | None = None
    viewer: str | None = None
    bundle: str | None = None


def _valid_handler(handler):
    if (
        not isinstance(handler, PreviewHandler) or not _EXTENSION.fullmatch(handler.extension)
        or handler.extension in BUILTIN_EXTENSIONS or not callable(handler.validate)
    ):
        return False
    if handler.mode == "pdf":
        return callable(handler.convert)
    return (
        handler.mode == "inline" and _MIME_TYPE.fullmatch(handler.mime_type or "")
        and _VIEWER.fullmatch(handler.viewer or "") and _BUNDLE.fullmatch(handler.bundle or "")
    )


def registered_handlers() -> dict[str, PreviewHandler]:
    handlers = {}
    conflicts = set()
    for path in frappe.get_hooks(HOOK, default=[]):
        try:
            handler = frappe.get_attr(path)()
            if not _valid_handler(handler):
                raise ValueError("Invalid DMS preview handler declaration")
        except Exception:
            frappe.logger("dinext_dms").exception("Could not register DMS preview handler %s", path)
            continue
        extension = handler.extension
        if extension in conflicts or extension in handlers:
            handlers.pop(extension, None)
            conflicts.add(extension)
            frappe.logger("dinext_dms").warning("Conflicting DMS preview handlers for %s", extension)
        else:
            handlers[extension] = handler
    return handlers


def handler_for(extension: str) -> PreviewHandler | None:
    return None if extension in BUILTIN_EXTENSIONS else registered_handlers().get(extension)


def allowed_upload_extensions() -> set[str]:
    return set(BUILTIN_EXTENSIONS) | registered_handlers().keys()


def _validate_dxf(content):
    if content.startswith(b"AutoCAD Binary DXF\r\n\x1a\x00"):
        return
    if not _DXF_SECTION.match(content[:65536].removeprefix(b"\xef\xbb\xbf")):
        frappe.throw(_("The file is not a valid DXF drawing."))


def dxf_handler():
    from dinext_dms.dxf_preview import convert

    return PreviewHandler(".dxf", _validate_dxf, "pdf", convert=convert)


def _glb_json(content):
    magic, version, length, json_size, chunk = unpack_from("<4sIII4s", content)
    json_end = 20 + json_size
    if magic != b"glTF" or version != 2 or length != len(content) or chunk != b"JSON":
        raise ValueError
    if json_size % 4 or json_end > length:
        raise ValueError
    binary_size = None
    offset = json_end
    while offset < length:
        size, chunk = unpack_from("<I4s", content, offset)
        next_offset = offset + 8 + size
        if size % 4 or next_offset > length or chunk == b"JSON":
            raise ValueError
        if chunk == b"BIN\x00":
            if offset != json_end:
                raise ValueError
            binary_size = size
        offset = next_offset
    document = json.loads(content[20:json_end].decode("utf-8"))
    if not isinstance(document, dict):
        raise ValueError
    asset = document.get("asset")
    if not isinstance(asset, dict) or asset.get("version") != "2.0":
        raise ValueError
    return document, binary_size


def _embedded_glb_data(uri, media_types):
    if not isinstance(uri, str):
        raise ValueError
    header, _, payload = uri.partition(",")
    if header.lower() not in media_types:
        frappe.throw(_("Use a GLB with embedded resources and standard, uncompressed geometry and textures."))
    data = b64decode(payload, validate=True)
    if not data:
        raise ValueError
    return data


def _validate_glb(content):
    try:
        document, binary_size = _glb_json(content)
        buffers = document.get("buffers", [])
        images = document.get("images", [])
        if not isinstance(buffers, list) or not isinstance(images, list):
            raise ValueError
        if not all(isinstance(item, dict) for item in (*buffers, *images)):
            raise ValueError
        extensions = set(document.get("extensionsUsed", [])) | set(document.get("extensionsRequired", []))
        if extensions & _GLB_DECODER_EXTENSIONS:
            frappe.throw(_("Use a GLB with embedded resources and standard, uncompressed geometry and textures."))
        for index, entry in enumerate(buffers):
            size = entry.get("byteLength")
            if type(size) is not int or size <= 0:
                raise ValueError
            if "uri" in entry:
                data = _embedded_glb_data(entry["uri"], {
                    "data:application/octet-stream;base64",
                    "data:application/gltf-buffer;base64",
                })
                if len(data) != size:
                    raise ValueError
            elif index != 0 or binary_size is None or not 0 <= binary_size - size <= 3:
                raise ValueError
        for image in images:
            if "uri" in image:
                _embedded_glb_data(image["uri"], {"data:image/png;base64", "data:image/jpeg;base64"})
    except (ValueError, StructError, TypeError, RecursionError):
        frappe.throw(_("The file is not a valid GLB 2.0 model."))


def glb_handler():
    return PreviewHandler(
        ".glb", _validate_glb, "inline", mime_type="model/gltf-binary",
        viewer="dinext_dms.glb", bundle="dinext-dms-glb.bundle.js",
    )
