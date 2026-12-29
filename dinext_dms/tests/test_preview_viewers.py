from base64 import b64encode
from io import BytesIO
from subprocess import TimeoutExpired
from unittest.mock import patch

import ezdxf
import frappe
import pypdfium2
from frappe.tests.utils import FrappeTestCase
from PIL import Image

from dinext_dms import api, console, processing
from dinext_dms import constants as c
from dinext_dms.ingestion import ingest, validate_upload
from dinext_dms.revisions import register_archive
from dinext_dms.storage import remove_blob, version_for
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed
from dinext_dms.tests.preview_samples import drawing_dxf, dxf_bytes, model_glb, pack_glb


def third_party():
    from dinext_dms.preview_handlers import PreviewHandler

    def validate(content):
        if content != b"sample":
            frappe.throw("Invalid test format.")

    return PreviewHandler(".cadtest", validate, "inline", mime_type="application/octet-stream",
                          viewer="other.preview", bundle="other-preview.bundle.js")


class TestPreviewViewers(FrappeTestCase):
    def test_registered_format_uses_the_apps_validator(self):
        get_hooks = frappe.get_hooks

        def hooks(name=None, *args, **kwargs):
            if name == "dinext_dms_preview_handlers":
                return ["dinext_dms.tests.test_preview_viewers.third_party"]
            return get_hooks(name, *args, **kwargs)

        with patch.object(frappe, "get_hooks", side_effect=hooks):
            self.assertIn(".cadtest", console.options()["upload_limits"]["managed"]["allowed_file_types"])
            self.assertEqual(validate_upload("example.CADTEST", b"sample"), "example.CADTEST")
            with self.assertRaises(frappe.ValidationError):
                validate_upload("example.cadtest", b"invalid")

    def test_rejects_duplicate_registration(self):
        get_hooks = frappe.get_hooks
        path = "dinext_dms.tests.test_preview_viewers.third_party"

        def hooks(name=None, *args, **kwargs):
            return [path, path] if name == "dinext_dms_preview_handlers" else get_hooks(name, *args, **kwargs)

        with patch.object(frappe, "get_hooks", side_effect=hooks):
            with self.assertRaises(frappe.ValidationError):
                validate_upload("example.cadtest", b"sample")
            self.assertEqual(validate_upload("note.txt", b"normal text"), "note.txt")

    def test_accepts_a_self_contained_glb(self):
        self.assertEqual(validate_upload("model.GLB", model_glb()), "model.GLB")
        self.assertEqual(processing._process_original("model.glb", model_glb()), ("", None))
        with BytesIO() as output:
            Image.new("RGB", (1, 1), "blue").save(output, format="PNG")
            texture = "data:image/png;base64," + b64encode(output.getvalue()).decode("ascii")
        content = pack_glb({
            "asset": {"version": "2.0"},
            "buffers": [
                {"byteLength": 4},
                {"uri": "data:application/octet-stream;base64,YWJj", "byteLength": 3},
            ],
            "images": [{"uri": texture}],
        }, b"mesh", extra_chunks=((b"META", b"extra"),))
        self.assertEqual(validate_upload("embedded.glb", content), "embedded.glb")
        content = pack_glb({"asset": {"version": "2.0"}}, extra_chunks=((b"META", b"extra"),))
        self.assertEqual(validate_upload("extra.glb", content), "extra.glb")

    def test_rejects_glb_with_inconsistent_size_or_external_assets(self):
        for content in (
            model_glb()[:-1],
            pack_glb({"asset": {"version": "2.0"}, "buffers": [{"uri": "mesh.bin", "byteLength": 24}]}),
            pack_glb({"asset": {"version": "2.0"}, "images": [{"uri": "texture.png"}]}),
            pack_glb({"asset": {"version": "2.0"}, "images": [{"uri": "data:image/png;base64,invalid!"}]}),
            pack_glb({"asset": {"version": "2.0"}, "images": [{"uri": "data:image/svg+xml;base64,YWJj"}]}),
            pack_glb({
                "asset": {"version": "2.0"},
                "buffers": [{"uri": "data:application/octet-stream;base64,YWJj", "byteLength": 4}],
            }),
            pack_glb({"asset": {"version": "2.0"}}, extra_chunks=((b"JSON", b"extra"),)),
            pack_glb({"asset": {"version": "2.0"}}, b"mesh", extra_chunks=((b"BIN\0", b"extra"),)),
        ):
            with self.subTest(content=content[:12]), self.assertRaises(frappe.ValidationError):
                validate_upload("model.glb", content)

    def test_renders_nonempty_dxf_sheets_in_tab_order(self):
        content = drawing_dxf(binary=True)
        self.assertEqual(validate_upload("plate.dxf", content), "plate.dxf")
        _, data = processing._process_original("plate.dxf", content)
        with pypdfium2.PdfDocument(data) as pdf:
            self.assertEqual(len(pdf), 2)
            self.assertGreater(pdf[0].get_width(), pdf[0].get_height())
            self.assertLess(pdf[1].get_width(), pdf[1].get_height())

    def test_renders_one_model_space_page_when_no_sheet_is_drawn(self):
        drawing = ezdxf.new("R2010")
        drawing.modelspace().add_circle((10, 10), 8)
        sheet = drawing.layout()
        sheet.page_setup(size=(210, 297), margins=(0, 0, 0, 0))
        for outside_paper in (False, True):
            with self.subTest(outside_paper=outside_paper):
                if outside_paper:
                    sheet.add_line((400, 400), (450, 450))
                content = dxf_bytes(drawing)
                self.assertEqual(validate_upload("model.dxf", content), "model.dxf")
                _, data = processing._process_original("model.dxf", content)
                with pypdfium2.PdfDocument(data) as pdf:
                    self.assertEqual(len(pdf), 1)
                    self.assertGreater(pdf[0].get_width(), pdf[0].get_height())

    def test_uses_model_space_if_the_sheet_contains_only_nonprinting_objects(self):
        drawing = ezdxf.new("R2010")
        drawing.modelspace().add_circle((10, 10), 8)
        drawing.layers.new("nonprinting", dxfattribs={"plot": 0})
        sheet = drawing.layout()
        sheet.page_setup(size=(210, 297))
        sheet.add_line((20, 20), (80, 60), dxfattribs={"layer": "nonprinting"})
        _, data = processing._process_original("model.dxf", dxf_bytes(drawing))
        with pypdfium2.PdfDocument(data) as pdf:
            self.assertEqual(len(pdf), 1)
            self.assertGreater(pdf[0].get_width(), pdf[0].get_height())

    def test_honors_plot_rotation(self):
        drawing = ezdxf.new("R2010")
        sheet = drawing.layout()
        sheet.page_setup(size=(210, 297), rotation=1)
        sheet.add_line((20, 20), (80, 60))
        _, data = processing._process_original("rotated.dxf", dxf_bytes(drawing))
        with pypdfium2.PdfDocument(data) as pdf:
            self.assertGreater(pdf[0].get_width(), pdf[0].get_height())

    def test_converts_a_text_dxf_with_a_unicode_bom(self):
        content = b"\xef\xbb\xbf" + drawing_dxf(sheets=False)
        self.assertEqual(validate_upload("model.dxf", content), "model.dxf")
        _, data = processing._process_original("model.dxf", content)
        self.assertTrue(data.startswith(b"%PDF-"))

    def test_retries_a_failed_dxf_preview_without_changing_the_original(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        seed(with_workflow=False)
        frappe.set_user(AUTHOR)
        original = drawing_dxf(sheets=False)
        with patch.object(frappe, "enqueue"), patch.object(frappe.db, "commit"):
            revision = ingest(title="Pilot drawing", filename="plate.dxf", content=original, company=COMPANY,
                              category=ARCHIVE_CATEGORY, operation_id=frappe.generate_hash(length=24))
            register_archive(revision.name, frappe.generate_hash(length=24))
            version_name = revision.source_version_id
            for failure in (
                patch("dinext_dms.dxf_preview.subprocess.run", side_effect=TimeoutExpired("convert", 180)),
                patch("dinext_dms.dxf_preview.convert", return_value=None),
                patch("dinext_dms.storage.MAX_PREVIEW_SIZE", 512),
            ):
                with failure:
                    processing.process_version(revision.document, version_name)
                version = version_for(revision.document, version_name)
                self.assertEqual(version.preview_status, "Failed")
                self.assertEqual(api.read_revision(revision.name, "original").get_data(), original)
                api.retry_processing(revision.name)
                self.assertEqual(version_for(revision.document, version_name).preview_status, "Pending")
            processing.process_version(revision.document, version_name)
            converted = version_for(revision.document, version_name)
            self.assertEqual(converted.preview_status, "Completed")
            self.addCleanup(remove_blob, version_name, "preview", converted.preview_checksum)
        self.assertEqual(api.read_revision(revision.name, "original").get_data(), original)
        with pypdfium2.PdfDocument(api.read_revision(revision.name, "preview").get_data()) as pdf:
            self.assertEqual(len(pdf), 1)
        self.assertEqual(api.read_revision(revision.name, "thumbnail").mimetype, "image/png")

    def test_glb_preview_serves_exact_bytes_and_rechecks_permission(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        seed(with_workflow=False)
        category = frappe.get_doc({
            "doctype": c.CATEGORY, "category_name": "GLB " + frappe.generate_hash(length=12),
            c.CATEGORY_MODE: c.ARCHIVE, "roles_with_access": [{"role": c.READER}],
            "custom_dinext_full_roles": [{"role": c.READER}],
        }).insert()
        frappe.set_user(AUTHOR)
        original = model_glb()
        revision = ingest(title="Pilot model", filename="pilot.glb", content=original, company=COMPANY,
                          category=category.name, operation_id=frappe.generate_hash(length=24))
        register_archive(revision.name, frappe.generate_hash(length=24))
        self.assertEqual(api.read_revision(revision.name, "original").get_data(), original)
        frappe.set_user(READER)
        preview = api.read_revision(revision.name, "inline")
        self.assertEqual(preview.mimetype, "model/gltf-binary")
        self.assertEqual(preview.headers["Cache-Control"], "private, no-store")
        self.assertEqual(preview.get_data(), original)
        item = console.get_document(revision.document)["history"][0]
        self.assertEqual(item["inline_preview"]["viewer"], "dinext_dms.glb")
        frappe.set_user("Administrator")
        category.set("roles_with_access", [{"role": c.EDITOR}])
        category.set("custom_dinext_full_roles", [{"role": c.EDITOR}])
        category.save()
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(revision.name, "inline")
