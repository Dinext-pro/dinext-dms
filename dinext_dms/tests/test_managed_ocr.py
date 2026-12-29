from datetime import datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import subprocess

import frappe
import pikepdf
from PIL import Image, ImageDraw, ImageFont
from document_management.frappe_document_management.utils import ocr_worker

from dinext_dms import processing, storage
from dinext_dms.revisions import revision_text


COVER = "Synthetic digital cover for the archive inspection"
SCAN = "Synthetic cobalt ledger 417"


def sample_pdf(*pages):
    """A page is either selectable text or the same phrase drawn into an image."""
    with pikepdf.Pdf.new() as pdf:
        for text, scanned in pages:
            if scanned:
                with Image.new("RGB", (1550, 600), "white") as image, BytesIO() as source:
                    ImageDraw.Draw(image).text(
                        (80, 155), text, font=ImageFont.truetype("DejaVuSans.ttf", 66), fill="black"
                    )
                    image.save(source, format="PDF", resolution=150)
                    with pikepdf.Pdf.open(source) as raster:
                        pdf.pages.extend(raster.pages)
            else:
                page = pdf.add_blank_page(page_size=(744, 288))
                page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pikepdf.Dictionary(
                    Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica,
                )))
                page.Contents = pdf.make_stream(f"BT /F1 18 Tf 30 160 Td ({text}) Tj ET".encode())
        with BytesIO() as output:
            pdf.save(output)
            return output.getvalue()


class TestManagedOCR(TestCase):
    def setUp(self):
        self.settings = frappe._dict(ocr_mode="Auto", ocr_language="rus", ocr_min_text_chars=1,
                                     ocr_archive_generation="Auto")
        self.enterContext(patch.object(frappe, "get_single", return_value=self.settings))
        self.enterContext(patch.object(frappe, "conf", frappe._dict()))
        self.source = sample_pdf((COVER, False), (SCAN, True))
        self.recognized = sample_pdf((COVER, False), (SCAN, False))
        self.commands = []
        self.timeouts = []
        self.enterContext(patch.object(ocr_worker, "_ocr_timeout_minutes", return_value=7))
        self.returncode = 0
        self.enterContext(patch.object(subprocess, "run", side_effect=self.run_recognizer))

    def run_recognizer(self, command, **kwargs):
        self.commands.append(command)
        self.timeouts.append(kwargs["timeout"])
        if self.returncode and kwargs.get("check"):
            raise subprocess.CalledProcessError(self.returncode, command)
        Path(command[-1]).write_bytes(self.recognized)
        return subprocess.CompletedProcess(command, self.returncode, "", "")

    def test_mixed_pdf_keeps_page_numbers_native_text_and_searchable_preview(self):
        text, preview = processing._process_original("mixed.pdf", self.source)
        self.assertEqual(text.split("\f"), [COVER, SCAN])
        self.assertEqual(preview, self.recognized)
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(self.timeouts, [7 * 60 - 30])
        self.assertEqual(self.commands[0][self.commands[0].index("-l") + 1], "rus")

    def test_digital_pdf_uses_the_configured_threshold_and_modes(self):
        self.source = self.recognized = sample_pdf((COVER, False))
        self.assertEqual(processing._process_original("cover.pdf", self.source), (COVER, None))
        self.assertEqual(self.commands, [])
        self.settings.ocr_min_text_chars = 200
        self.assertEqual(processing._process_original("cover.pdf", self.source), (COVER, self.recognized))
        self.assertIn("--skip-text", self.commands[-1])
        self.settings.ocr_min_text_chars = 1
        self.settings.ocr_archive_generation = "Always"
        for mode, flag in (("Auto", "--skip-text"), ("Redo", "--redo-ocr"), ("Force", "--force-ocr")):
            self.settings.ocr_mode = mode
            with self.subTest(mode=mode):
                self.assertEqual(processing._process_original("cover.pdf", self.source), (COVER, self.recognized))
                self.assertIn(flag, self.commands[-1])

    def test_off_keeps_a_scan_without_calling_ocr_and_never_keeps_only_its_text(self):
        scan = sample_pdf((SCAN, True))
        self.settings.ocr_mode = "Off"
        self.assertEqual(processing._process_original("scan.pdf", scan), ("", None))
        self.assertEqual(self.commands, [])
        self.settings.ocr_mode = "Auto"
        self.settings.ocr_archive_generation = "Never"
        self.recognized = sample_pdf((SCAN, False))
        self.assertEqual(processing._process_original("scan.pdf", scan), (SCAN, None))

    def test_retry_after_missing_language_preserves_signed_original_and_manual_correction(self):
        temporary = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(frappe, "get_site_path", side_effect=lambda *parts: str(Path(temporary, *parts))))
        self.enterContext(patch.object(storage.file_crypto, "file_encryption_enabled", return_value=False))
        digest = sha256(self.source).hexdigest()
        self.assertEqual(storage.write_blob("tech-v1", "original", self.source), digest)
        version = frappe._dict(name="tech-v1", file_name="mixed.pdf", file_checksum=digest,
                               ocr_status="Pending", ocr_content="Earlier OCR")
        revision = frappe._dict(current_field_values='{"ocr_content":"Manual correction"}', original_sha256=digest)
        self.enterContext(patch.object(processing, "_job_fields", return_value=version))
        self.enterContext(patch.object(processing, "version_for", return_value=version))
        self.enterContext(patch.object(frappe, "generate_hash", return_value="lease"))
        self.enterContext(patch.object(frappe, "db", Mock()))
        frappe.db.get_value.return_value = len(self.source)
        self.enterContext(patch.object(processing, "now_datetime", return_value=datetime(2026, 12, 3)))
        frappe.db.set_value.side_effect = lambda doctype, key, changes: version.update(changes)
        self.enterContext(patch.object(frappe, "logger"))
        self.enterContext(patch("dinext_dms.search.index_processed_version"))
        enqueue_tags = self.enterContext(patch("dinext_dms.tagging.enqueue_revision_tags"))
        self.enterContext(patch.object(frappe, "enqueue"))
        self.returncode = 3
        processing.process_version("doc", version.name)
        self.assertEqual((version.ocr_status, version.preview_checksum, version.ocr_content), ("Failed", None, "Earlier OCR"))
        enqueue_tags.assert_not_called()

        self.returncode = 0
        processing.enqueue_processing("doc", version.name, retry=True)
        self.assertEqual(version.ocr_status, "Pending")
        self.assertGreaterEqual(frappe.enqueue.call_args.kwargs["timeout"], 7 * 60)
        processing.process_version("doc", version.name)
        self.assertEqual(version.ocr_status, "Completed")
        enqueue_tags.assert_called_once_with("doc", version=version.name)
        self.assertEqual(version.ocr_content.split("\f"), [COVER, SCAN])
        self.assertEqual(revision_text(revision, version.ocr_content), "Manual correction")
        self.assertEqual(storage.read_blob(version.name, "original", revision.original_sha256), self.source)
        self.assertEqual(storage.read_blob(version.name, "preview", version.preview_checksum), self.recognized)
        self.assertNotEqual(version.preview_checksum, digest)
        self.assertTrue(all("private" in p.parts for p in Path(temporary).rglob("*") if p.is_file()))



class TestLocalOCREngines(TestCase):
    def setUp(self):
        self.settings = frappe._dict(ocr_mode="Auto", ocr_archive_generation="Auto", ocr_language="eng",
                                     ocr_min_text_chars=1)
        self.enterContext(patch.object(frappe, "get_single", return_value=self.settings))
        self.enterContext(patch.object(ocr_worker, "_ocr_timeout_minutes", return_value=5))

    def test_real_mixed_pdf_has_searchable_text_on_both_pages(self):
        original = sample_pdf((COVER, False), (SCAN, True))
        text, preview = processing._process_original("mixed.pdf", original)
        self.assertEqual(text.split("\f"), [COVER, SCAN])
        self.assertNotEqual(sha256(preview).digest(), sha256(original).digest())
        self.assertEqual(ocr_worker._extract_pdf_pages(BytesIO(preview)), [COVER, SCAN])

    def test_missing_language_and_retry_on_a_scanned_pdf(self):
        original = sample_pdf((SCAN, True))
        self.settings.ocr_language = "synthetic_language_unavailable"
        with self.assertRaises(subprocess.CalledProcessError):
            processing._process_original("scan.pdf", original)
        self.settings.ocr_language = "rus+eng"
        text, preview = processing._process_original("scan.pdf", original)
        self.assertEqual(text, SCAN)
        self.assertEqual(ocr_worker._extract_pdf_pages(BytesIO(preview)), [SCAN])

    def test_office_conversion_uses_private_working_pdf_even_with_ocr_off(self):
        from zipfile import ZipFile

        self.settings.ocr_mode = "Off"
        self.settings.ocr_archive_generation = "Never"
        with BytesIO() as output:
            with ZipFile(output, "w") as office:
                office.writestr("[Content_Types].xml",
                    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                    '<Override PartName="/word/document.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
                office.writestr("_rels/.rels",
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Target="word/document.xml" '
                    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"/></Relationships>')
                office.writestr("word/document.xml",
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    f'<w:body><w:p><w:r><w:t>{COVER}</w:t></w:r></w:p></w:body></w:document>')
            original = output.getvalue()
        text, preview = processing._process_original("letter.docx", original)
        self.assertEqual(text, COVER)
        self.assertEqual(ocr_worker._extract_pdf_pages(BytesIO(preview)), [COVER])
