import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dinext_dms.tests import release_browser as browser


class TestReleaseBrowserSessions(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.manifest = Path(folder) / "browser.json"
        self.fixture = {"editor": "editor@example.test", "reviewers": {}}
        self.active = {"existing-session": "Administrator"}
        self.frappe = SimpleNamespace(local=SimpleNamespace(), _dict=dict, db=Mock())
        self.frappe.db.get_value.side_effect = self.lookup
        self.enterContext(patch.object(browser, "frappe", self.frappe))
        self.deleted = self.enterContext(patch.object(browser, "delete_session", side_effect=self.delete_session))

    def lookup(self, doctype, reference, _fields, **_kwargs):
        if doctype == "User":
            return reference, "System User"
        return self.active.get(reference["sid"])

    def delete_session(self, sid, user, **_kwargs):
        self.assertEqual(self.active.pop(sid), user)

    def create_session(self, user, *, session_end, **_kwargs):
        now = datetime.now(timezone.utc)
        expires = datetime.fromisoformat(session_end)
        self.assertLess(now, expires)
        self.assertLessEqual(expires, now + timedelta(minutes=45))
        sid = "test-session-" + user
        self.active[sid] = user
        return SimpleNamespace(sid=sid)

    def check_private_record(self):
        self.assertEqual(S_IMODE(self.manifest.stat().st_mode), 0o600)
        self.assertEqual(
            json.loads(self.manifest.read_text())["dmsSessions"],
            {"Administrator": "test-session-Administrator"},
        )

    def check_cleanup(self):
        self.assertEqual(self.active, {"existing-session": "Administrator"})
        self.assertFalse(self.manifest.exists())
        self.frappe.db.rollback.assert_called_once()
        self.frappe.db.commit.assert_called_once()

    def test_second_session_failure_closes_only_the_session_already_created(self):
        def fail_second(user, **kwargs):
            if user == self.fixture["editor"]:
                self.check_private_record()
                raise RuntimeError("Second session failed")
            return self.create_session(user, **kwargs)

        with patch.object(browser, "Session", side_effect=fail_second):
            with self.assertRaisesRegex(RuntimeError, "Second session failed"):
                browser.create_sessions(self.fixture, self.manifest)

        self.deleted.assert_called_once()
        self.check_cleanup()

    def test_second_session_manifest_failure_closes_both_created_sessions(self):
        persist = browser.persist_manifest

        def fail_second_write(path, manifest):
            if len(manifest["dmsSessions"]) == 2:
                self.check_private_record()
                raise OSError("Could not update the private manifest")
            persist(path, manifest)

        with patch.object(browser, "Session", side_effect=self.create_session):
            with patch.object(browser, "persist_manifest", side_effect=fail_second_write):
                with self.assertRaisesRegex(OSError, "Could not update the private manifest"):
                    browser.create_sessions(self.fixture, self.manifest)

        self.assertEqual(self.deleted.call_count, 2)
        self.check_cleanup()
