"""Integration contracts for upstream sharing controls, native dates, and folder imports."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import quote

import frappe
from werkzeug.wrappers import Request

from document_management.frappe_document_management.utils import document_sharing as native


class TestGuestViewRequests(TestCase):
    def test_negative_view_limit_is_rejected_instead_of_creating_an_unlimited_link(self):
        with (
            patch.object(frappe, "_", side_effect=str),
            patch.object(frappe, "throw", side_effect=frappe.ValidationError),
        ):
            for limit in (-1, "-1", -0.5):
                with self.subTest(limit=limit), self.assertRaises(frappe.ValidationError):
                    native.share_controls(limit)
            self.assertEqual(native.share_controls(0)["max_views"], 0)

    def test_unlock_cookie_round_trips_through_frappe_cookie_encoding(self):
        token = native._token_hash("synthetic-share")
        digest = native._passcode_hash("sample-passcode")
        with patch.object(native, "_unlock_signing_key", return_value=b"synthetic-site-key"):
            signed = native._sign_unlock_cookie(token, digest)
            # Frappe's CookieManager percent-encodes values before writing Set-Cookie.
            request = Request.from_values(headers={"Cookie": f"{native.SHARE_UNLOCK_COOKIE}={quote(signed)}"})
            with patch.object(frappe, "local", SimpleNamespace(request=request)):
                self.assertTrue(native._is_authorized_for_passcode({"passcode_hash": digest}, token))

    def test_anonymous_browsers_on_the_same_ip_have_independent_view_limits(self):
        token = native._token_hash("synthetic-share")
        store = {}
        class Cache:
            def get_value(self, key):
                return store.get(key)

            def set_value(self, key, value, expires_in_sec=None):
                store[key] = value

        with patch.object(frappe, "cache", return_value=Cache()):
            for index in (1, 2):
                request = Request.from_values()
                with patch.object(frappe, "local", SimpleNamespace(request=request)):
                    self.assertFalse(native._is_recent_view(token), f"new browser {index}")
                    native._mark_recent_view(token)
                    self.assertTrue(native._is_recent_view(token))

    def test_download_get_commits_the_count_before_remembering_the_view(self):
        from datetime import datetime

        callbacks = []
        flags = frappe._dict(commit=False)
        link = frappe._dict(name="synthetic", max_views=1)
        database = SimpleNamespace(
            sql=lambda query, *args: [(1,)] if "ROW_COUNT()" in query else None,
            after_commit=SimpleNamespace(add=callbacks.append),
        )
        with (
            patch.object(frappe, "db", database),
            patch.object(frappe, "flags", flags),
            patch.object(frappe, "local", SimpleNamespace(request=Request.from_values(method="GET"))),
            patch.object(native, "now_datetime", return_value=datetime(2026, 1, 1)),
            patch.object(native, "_is_recent_view", return_value=False),
            patch.object(native, "_mark_recent_view") as remember,
        ):
            native._consume_share_view(link, token_hash="synthetic-hash")
            self.assertTrue(flags.commit)
            remember.assert_not_called()
            for complete in callbacks:
                complete()
            remember.assert_called_once_with("synthetic-hash")

    def test_recent_http_view_rechecks_revocation_before_serving_bytes(self):
        def deny(message, exc=None):
            raise (exc or frappe.ValidationError)(message)

        with (
            patch.object(frappe, "db", SimpleNamespace(get_value=lambda *args, **kwargs: frappe._dict(enabled=0))),
            patch.object(frappe, "local", SimpleNamespace(request=Request.from_values(method="GET"))),
            patch.object(frappe, "throw", side_effect=deny),
            patch.object(frappe, "_", side_effect=str),
            patch.object(native, "_is_recent_view", return_value=True),
            self.assertRaises(frappe.PermissionError),
        ):
            native._consume_share_view(frappe._dict(name="synthetic", max_views=1), token_hash="synthetic-hash")


class TestFolderDestination(TestCase):
    def test_retried_input_reuses_the_draft_key_and_changed_bytes_get_a_new_key(self):
        from dinext_dms import lifecycle

        records = {}
        def ingest(**values):
            name = records.setdefault(values["operation_id"], f"DOC-{len(records) + 1}")
            self.assertEqual(values["company"], "Example Company")
            self.assertNotIn("management_mode", values)
            self.assertEqual(values["category"], "Contracts")
            return frappe._dict(document=name)

        with (
            TemporaryDirectory() as directory,
            patch("document_management.frappe_document_management.utils.folder_ingestion._settings", return_value={
                "source_path": Path(directory), "done_path": Path(directory) / "done",
                "error_path": Path(directory) / "error", "map_subfolders_to_category": False,
            }),
            patch.object(frappe, "session", frappe._dict(user="owner@example.test")),
            patch.object(lifecycle, "roles", return_value={"Dinext DMS Editor"}),
            patch.object(lifecycle, "category_allowed", return_value=True),
            patch.object(lifecycle, "company_allowed", return_value=True),
            patch.object(lifecycle, "get_default_company", return_value="Example Company"),
            patch.object(lifecycle, "ingest", side_effect=ingest),
        ):
            path = Path(directory) / "contract.txt"
            path.write_text("first content")
            self.assertEqual(lifecycle.ingest_folder_file(path, "Contracts")["docname"], "DOC-1")
            self.assertEqual(lifecycle.ingest_folder_file(path, "Contracts")["docname"], "DOC-1")
            path.write_text("different content")
            self.assertEqual(lifecycle.ingest_folder_file(path, "Contracts")["docname"], "DOC-2")

    def test_disallowed_default_company_stops_before_ingestion(self):
        from dinext_dms import lifecycle

        def deny(message, exc=None):
            raise (exc or frappe.ValidationError)(message)

        with (
            patch.object(frappe, "session", frappe._dict(user="owner@example.test")),
            patch.object(frappe, "throw", side_effect=deny),
            patch.object(lifecycle, "_", side_effect=str),
            patch.object(lifecycle, "roles", return_value={"Dinext DMS Editor"}),
            patch.object(lifecycle, "category_allowed", return_value=True),
            patch.object(lifecycle, "get_default_company", return_value="Other Company"),
            patch.object(lifecycle, "company_allowed", return_value=False),
            patch.object(lifecycle, "ingest", side_effect=AssertionError("unexpected import")),
            self.assertRaises(frappe.ValidationError),
        ):
            lifecycle.ingest_folder_file(Path("contract.txt"), "Contracts")

    def test_disabled_folder_owner_moves_the_input_to_the_ordinary_error_report(self):
        from document_management.frappe_document_management.utils import folder_ingestion as folder

        with TemporaryDirectory() as directory:
            source = Path(directory)
            incoming = source / "contract.txt"
            incoming.write_text("test contract")
            config = {
                "source_path": source, "done_path": source / "done", "error_path": source / "error",
                "default_owner": "disabled@example.test", "default_category": "Contracts",
                "min_file_age_seconds": 0, "map_subfolders_to_category": False,
            }
            with (
                patch.object(folder, "_settings", return_value=config),
                patch.object(folder, "_", side_effect=str),
                patch.object(frappe, "session", frappe._dict(user="Administrator")),
                patch.object(frappe, "db", SimpleNamespace(exists=lambda *args: False, rollback=lambda: None)),
                patch.object(frappe, "get_hooks", return_value=["dinext_dms.lifecycle.ingest_folder_file"]),
                patch.object(frappe, "set_user"),
                patch.object(frappe, "throw", side_effect=frappe.ValidationError),
                patch.object(frappe, "log_error"),
            ):
                report = folder.ingest_configured_folder()
            self.assertEqual((report["processed"], report["imported"]), (1, []))
            failure, = report["failed"]
            self.assertEqual(Path(failure["destination"]).read_text(), "test contract")
            self.assertIn("enabled folder ingestion owner", Path(failure["error_note"]).read_text())
            self.assertFalse(incoming.exists())


class TestLifecyclePermissions(TestCase):
    def test_reminder_uses_the_title_its_owner_can_still_read(self):
        from dinext_dms import constants as c, lifecycle

        parent = frappe._dict(
            name="DOC-1", owner="owner@example.test", title="unreadable working title",
            **{c.OWNER_FIELD: c.PROVIDER, c.EFFECTIVE: "R-1", c.WORKING: "R-2"},
        )
        revision = frappe._dict(name="R-1", document=parent.name, title="approved title")
        with (
            patch.object(frappe, "session", frappe._dict(user="Administrator")),
            patch.object(frappe, "db", SimpleNamespace(get_value=lambda *args: 1)),
            patch.object(frappe, "get_doc", side_effect=lambda dt, name: parent if dt == c.DOCUMENT else revision),
            patch.object(lifecycle, "document_allowed", return_value=True) as allowed,
            patch.object(lifecycle, "revision_allowed", return_value=True),
        ):
            self.assertEqual(lifecycle.can_receive_reminder(parent.name, parent.owner), {
                "title": "approved title", "link": "/app/document-management-console?document=DOC-1&revision=R-1",
            })
            self.assertFalse(lifecycle.can_receive_reminder(parent.name, "other@example.test"))
            allowed.return_value = False
            self.assertFalse(lifecycle.can_receive_reminder(parent.name, parent.owner))

    def test_edit_dates_uses_the_shared_edit_gateway(self):
        from dinext_dms import constants as c, document_fields, lifecycle

        data = frappe._dict(name="DOC-1", modified="2026-11-20", **{c.EFFECTIVE: "REV-1"})
        revision = frappe._dict(name="REV-1", modified="2026-11-21")
        with (
            patch.object(frappe, "local", SimpleNamespace(flags=frappe._dict(in_test=True))),
            patch.object(frappe, "get_doc", side_effect=[data, revision]),
            patch.object(lifecycle, "require_document") as allow,
            patch.object(document_fields, "stamp", return_value="revision-stamp") as read_stamp,
            patch.object(document_fields, "edit_managed") as edit,
        ):
            result = lifecycle.set_document_dates(data.name, "", "2027-02-02")
        dates = {"expiry_date": None, "review_date": "2027-02-02"}
        allow.assert_called_once_with(data, "edit")
        self.assertEqual(result, {"document": data.name, **dates})
        read_stamp.assert_called_once_with(data, revision)
        self.assertEqual(edit.call_args.args, (
            data.name, revision.name, {"review_date": dates["review_date"]}, "revision-stamp",
        ))

    def test_scheduler_omits_denied_owners_and_sends_each_allowed_reminder_once(self):
        from document_management.frappe_document_management.utils import archive_lifecycle as reminders
        from dinext_dms import constants as c

        sent = []
        logs = []
        def documents(doctype, filters, **kwargs):
            if "expiry_date" not in filters:
                return []
            return [
                {"name": name, "owner": name + "@example.test", "title": "private working title",
                 "expiry_date": "2026-01-08", c.OWNER_FIELD: c.PROVIDER}
                for name in ("visible", "denied")
            ]

        def log(values):
            return SimpleNamespace(insert=lambda **kwargs: logs.append(values))

        def logged(doctype, filters):
            return any(all(row[key] == value for key, value in filters.items()) for row in logs)

        database = SimpleNamespace(
            exists=logged, commit=lambda: None, get_value=lambda dt, name, field: name if field == "email" else "en",
        )
        with (
            patch.object(reminders, "_expiry_reminder_settings", return_value=(10, True)),
            patch.object(frappe.utils, "today", return_value="2026-01-10"),
            patch.object(frappe, "db", database),
            patch.object(frappe, "_", side_effect=lambda text, **kwargs: text),
            patch.object(frappe, "get_all", side_effect=documents),
            patch.object(frappe, "get_doc", side_effect=log),
            patch.object(frappe, "get_meta", return_value=SimpleNamespace(has_field=lambda name: True)),
            patch.object(frappe, "get_hooks", return_value={c.PROVIDER: ["reminder"]}),
            patch.object(frappe, "get_attr", return_value=lambda name, owner: {"title": "approved title", "link": "/app/document-management-console?document=visible&revision=R-1"} if name == "visible" else None),
            patch.object(frappe.utils, "get_url", side_effect=lambda path: "https://site.example.test" + path),
            patch.object(frappe, "sendmail", side_effect=lambda **message: sent.append(message)),
        ):
            self.assertEqual(reminders.notify_expiring_documents(), ["visible"])
            self.assertEqual(reminders.notify_expiring_documents(), [])
        self.assertEqual([row["for_user"] for row in logs], ["visible@example.test"])
        self.assertEqual(logs[0]["link"], "/app/document-management-console?document=visible&revision=R-1")
        self.assertIn("https://site.example.test/app/document-management-console?document=visible&amp;revision=R-1", sent[0]["message"])
        self.assertEqual([mail["recipients"] for mail in sent], [["visible@example.test"]])
        self.assertEqual(sent[0]["subject"], "Document approved title is expired on 2026-01-08")
