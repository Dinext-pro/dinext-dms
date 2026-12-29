from io import BytesIO
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from fpdf import FPDF
from PIL import Image

from dinext_dms import api, console
from dinext_dms import constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.storage import remove_blob, write_blob
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed
from dinext_dms.versions import version_filters


def sample_pdf(first_page=(255, 0, 0), second_page=(0, 0, 255)):
    pdf = FPDF(unit="pt", format=(100, 200))
    for color in (first_page, second_page):
        pdf.add_page()
        pdf.set_fill_color(*color)
        pdf.rect(0, 0, 100, 200, style="F")
        pdf.set_font("Helvetica", size=10)
        pdf.set_text_color(255)
        pdf.text(5, 15, "DMS test page")
    return bytes(pdf.output())


class TestRevisionThumbnail(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed(with_workflow=False)

    def tearDown(self):
        frappe.set_user("Administrator")

    def register(self, filename, content, *, category=ARCHIVE_CATEGORY):
        frappe.set_user(AUTHOR)
        revision = ingest(
            title="DMS Grid Thumbnail",
            filename=filename,
            content=content,
            operation_id=frappe.generate_hash(length=24),
            company=COMPANY,
            category=category,
            management_mode=c.ARCHIVE,
        )
        register_archive(revision.name, frappe.generate_hash(length=24))
        return revision

    def test_serves_first_page_and_rechecks_access_on_cache_hit(self):
        category = frappe.get_doc(
            {
                "doctype": c.CATEGORY,
                "category_name": "DMS Grid " + frappe.generate_hash(length=12),
                c.CATEGORY_MODE: c.ARCHIVE,
                "roles_with_access": [{"role": c.READER}],
                "custom_dinext_full_roles": [{"role": c.READER}],
            }
        ).insert()
        revision = self.register("grid.pdf", sample_pdf(), category=category.name)
        frappe.set_user(READER)
        result = api.read_revision(revision.name, "thumbnail")
        self.assertEqual(result.mimetype, "image/png")
        self.assertEqual(result.headers["Cache-Control"], "private, no-store")
        with Image.open(BytesIO(result.get_data())) as image:
            self.assertLessEqual(max(image.size), 320)
            self.assertEqual(image.convert("RGB").getpixel((image.width // 2, image.height // 2)), (255, 0, 0))

        with patch("dinext_dms.api.read_blob", side_effect=AssertionError("cached thumbnail reread its PDF")):
            self.assertEqual(api.read_revision(revision.name, "thumbnail").get_data(), result.get_data())

        frappe.set_user("Administrator")
        category.set("roles_with_access", [{"role": c.EDITOR}])
        category.set("custom_dinext_full_roles", [{"role": c.EDITOR}])
        category.save()
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(revision.name, "thumbnail")

    def test_updated_pdf_preview_has_a_distinct_thumbnail(self):
        revision = self.register("grid.pdf", sample_pdf())
        before = api.read_revision(revision.name, "thumbnail").get_data()
        checksum = write_blob(revision.source_version_id, "preview", sample_pdf((0, 175, 0)))
        frappe.db.after_rollback.add(lambda: remove_blob(revision.source_version_id, "preview", checksum))
        frappe.db.set_value(c.VERSION, version_filters(revision.document, name=revision.source_version_id), "preview_checksum", checksum)
        after = api.read_revision(revision.name, "thumbnail").get_data()

        self.assertNotEqual(after, before)
        with Image.open(BytesIO(after)) as image:
            self.assertEqual(image.convert("RGB").getpixel((image.width // 2, image.height // 2)), (0, 175, 0))

    def test_original_preview_is_scoped_to_the_selected_readable_revision(self):
        original = b"<strong>Published preview text</strong>"
        effective = self.register("original.txt", original)
        with BytesIO() as buffer:
            Image.new("RGB", (16, 12)).save(buffer, format="PNG")
            image = buffer.getvalue()
        working = ingest(
            title="DMS working image", filename="working.PNG", content=image,
            operation_id=frappe.generate_hash(length=24), document=effective.document,
        )
        for record, format_, sample, mimetype in (
            (effective, "txt", original, "text/plain"),
            (working, "png", image, "image/png"),
        ):
            with self.subTest(revision=record.name):
                card = console.open_document(record.document, record.name, sidebar=1)
                row = next(item for item in card["history"] if item["name"] == card["selected_revision"])
                self.assertFalse(row["preview_ready"])
                self.assertEqual(row.get("inline_preview"), {
                    "format": format_,
                    "url": f"/api/method/dinext_dms.api.read_revision?revision={record.name}&representation=inline",
                })
                response = api.read_revision(record.name, "inline")
                self.assertEqual(response.mimetype, mimetype)
                self.assertEqual(response.get_data(), sample)
                self.assertEqual(response.headers["Cache-Control"], "private, no-store")

        frappe.set_user(READER)
        card = console.open_document(effective.document, sidebar=1)
        self.assertEqual([row["name"] for row in card["history"]], [effective.name])
        self.assertEqual(card["history"][0]["inline_preview"]["format"], "txt")
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(working.name, "inline")

        with patch.object(console, "_add_file_metadata"):
            card = console.open_document(effective.document, effective.name, sidebar=1)
        self.assertNotIn("inline_preview", card["history"][0])

    def test_original_preview_uses_the_native_inline_formats_and_prefers_pdf(self):
        for extension, format_ in (("jpg", "JPEG"), ("tiff", "TIFF"), ("pdf", None)):
            with self.subTest(extension=extension):
                if format_:
                    with BytesIO() as buffer:
                        Image.new("RGB", (12, 12)).save(buffer, format=format_)
                        blob = buffer.getvalue()
                else:
                    blob = sample_pdf()
                revision = self.register(f"file.{extension}", blob)
                row, = console.open_document(revision.document, sidebar=1)["history"]
                self.assertEqual(row["preview_ready"], extension == "pdf")
                if extension == "jpg":
                    self.assertEqual(row.get("inline_preview", {}).get("format"), "jpg")
                else:
                    self.assertNotIn("inline_preview", row)
                self.assertEqual(api.read_revision(revision.name).get_data(), blob)
                if extension == "tiff":
                    with self.assertRaises(frappe.DoesNotExistError):
                        api.read_revision(revision.name, "inline")

    def test_missing_pdf_has_no_thumbnail(self):
        revision = self.register("grid.txt", b"no PDF preview")
        with self.assertRaises(frappe.DoesNotExistError):
            api.read_revision(revision.name, "thumbnail")
