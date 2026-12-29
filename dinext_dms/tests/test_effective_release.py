from unittest import TestCase
from unittest.mock import patch

import frappe

from dinext_dms import constants as c, revisions
from dinext_dms.identity import canonical_json


class TestEffectiveRelease(TestCase):
    def test_configured_intermediate_name_does_not_publish(self):
        for state in (c.APPROVED, c.REGISTERED):
            revision = frappe._dict(workflow_state=state, docstatus=0, review_requested=1)
            self.assertFalse(revisions.is_published_revision(revision))

    def test_waiting_and_superseded_have_distinct_display_and_editability(self):
        waiting = frappe._dict(workflow_state="Adopted", publication_status="Awaiting Effective Date",
                               docstatus=0, sealed_at="2026-12-01", approval_outcome="Approved")
        self.assertEqual(revisions.display_state(waiting), "Awaiting Effective Date")
        self.assertTrue(revisions.can_discard_revision(waiting))
        self.assertFalse(revisions.is_published_revision(waiting))
        waiting.update(publication_status="Effective", docstatus=1)
        self.assertTrue(revisions.is_published_revision(waiting))
        self.assertFalse(revisions.can_discard_revision(waiting))
        waiting.update(publication_status="Superseded", docstatus=2, superseded_by="next")
        self.assertEqual(revisions.display_state(waiting), "Superseded")
        self.assertFalse(revisions.is_published_revision(waiting))

    def test_edit_policy_uses_the_configured_outcome_even_if_stage_name_is_withdrawn(self):
        from dinext_dms.document_fields import _withdrawn

        revision = frappe._dict(workflow_state=c.WITHDRAWN, approval_outcome=c.APPROVED,
                                docstatus=1, publication_status=c.EFFECTIVE_STATUS)
        self.assertFalse(_withdrawn(revision))
        historical = frappe._dict(workflow_state=c.WITHDRAWN, docstatus=0)
        self.assertTrue(_withdrawn(historical))
        revision.update(workflow_state="Manager has signed", publication_status=c.WITHDRAWN, docstatus=0)
        self.assertTrue(_withdrawn(revision))

    def test_waiting_confidentiality_is_independent_of_the_final_workflow_label(self):
        from dinext_dms import access

        for label in (c.DRAFT, c.REJECTED, c.WITHDRAWN, c.APPROVED):
            revision = frappe._dict(name="v2", docstatus=0, workflow_state=label, approval_outcome=c.APPROVED,
                                    publication_status=c.AWAITING_EFFECTIVE_DATE, sealed_at="2028-02-28")
            parent = frappe._dict(name="document", **{c.EFFECTIVE: "v1", c.WORKING: "v2"})
            def allowed(doc, user, purpose="read", **kwargs):
                return purpose in {"read", "approve", "register"}
            with self.subTest(label=label), patch.object(access, "document_allowed", side_effect=allowed):
                self.assertFalse(access._revision_policy(revision, "reviewer", parent=parent))

    def test_activation_becomes_due_at_the_start_of_the_site_day(self):
        from datetime import datetime
        from dinext_dms import release

        for site_time, due in ((datetime(2028, 2, 29, 23, 59, 59), False), (datetime(2028, 3, 1), True)):
            with self.subTest(site_time=site_time), patch("frappe.utils.data.now_datetime", return_value=site_time):
                self.assertEqual(release.is_due("2028-03-01"), due)

    def test_effective_date_accepts_leap_days_and_rejects_invalid_or_zero_dates(self):
        from datetime import date
        from dinext_dms import release

        self.assertIsNone(release.effective_date(""))
        self.assertEqual(release.effective_date("2028-02-29"), date(2028, 2, 29))
        for value in ("2027-02-29", "0000-00-00", 0, False, [], "tomorrow"):
            with self.subTest(value=value), patch.object(release, "_", side_effect=str), patch.object(
                frappe, "throw", side_effect=frappe.ValidationError
            ), self.assertRaises(frappe.ValidationError):
                release.effective_date(value)

    def test_sealed_date_and_request_markers_are_immutable(self):
        from dinext_dms import release

        old = frappe._dict(sealed_at="2028-02-28", effective_date="2028-02-29", approval_outcome=c.APPROVED,
                           publication_status=c.AWAITING_EFFECTIVE_DATE)
        for key, value in (("effective_date", "2028-03-01"), ("approval_outcome", c.REJECTED),
                           ("publication_status", c.EFFECTIVE_STATUS), ("superseded_by", "another")):
            with self.subTest(key=key), patch.object(release, "_deny_change", side_effect=frappe.PermissionError):
                changed = frappe._dict(old)
                changed[key] = value
                with self.assertRaises(frappe.PermissionError):
                    release.guard_release_fields(changed, old, False, None)

    def test_replacing_legacy_effective_draft_preserves_its_explicit_history(self):
        from unittest.mock import Mock
        from dinext_dms import release

        parent = frappe._dict(name="document", **{c.EFFECTIVE: "historical", c.WORKING: "next"})
        saved = Mock(document=parent.name, docstatus=0, workflow_state=c.REGISTERED, publication_status=None)
        new = frappe._dict(document=parent.name, name="next")
        with patch.object(frappe, "get_doc", side_effect=(parent, saved)), patch.object(revisions, "verify_snapshot"):
            release.before_submit(new)
        saved.cancel.assert_not_called()
        self.assertEqual((saved.docstatus, saved.workflow_state, saved.publication_status), (0, c.REGISTERED, None))

    def test_ordinary_cancelled_history_is_not_labelled_superseded(self):
        revision = frappe._dict(workflow_state=c.APPROVED, docstatus=2)
        self.assertEqual(revisions.display_state(revision), c.APPROVED)
        self.assertFalse(revisions.can_discard_revision(revision))

    def test_prepared_draft_can_be_discarded_until_the_review_starts(self):
        draft = frappe._dict(workflow_state=c.DRAFT, docstatus=0)
        self.assertTrue(revisions.can_discard_revision(draft))
        draft.update(review_requested=1, publication_status=c.RELEASE_IN_REVIEW)
        self.assertTrue(revisions.can_discard_revision(draft))
        draft.sealed_at = "2026-12-02"
        self.assertFalse(revisions.can_discard_revision(draft))

    def test_no_decision_can_be_injected_on_draft_creation(self):
        from dinext_dms import release

        old = None
        record = frappe._dict(approval_outcome=c.APPROVED)
        with patch.object(release, "_deny_change", side_effect=frappe.PermissionError), self.assertRaises(frappe.PermissionError):
            release.guard_release_fields(record, old, False, "draft")

    def test_finalizing_other_source_cannot_write_marker(self):
        from dinext_dms import approvals, release
        from dinext_common.workflow_approval.scenarios import compat, service

        old = frappe._dict(review_requested=1, sealed_at="2026-12-02")
        record = frappe._dict(**old, docstatus=0, workflow_state="Adopted", approval_outcome=c.APPROVED)
        route = frappe._dict(workflow_state_field="workflow_state", states=[
            frappe._dict(state="Adopted", update_field="approval_outcome", update_value=c.APPROVED)
        ])
        with (
            patch.object(service, "active_process", return_value=frappe._dict(workflow="route")),
            patch.object(frappe, "get_doc", return_value=route),
            patch.object(approvals, "validate_outcome_route"),
            patch.object(compat, "transition_execution", return_value=None),
            patch.object(release, "_deny_change", side_effect=frappe.PermissionError),
            self.assertRaises(frappe.PermissionError),
        ):
            release.guard_release_fields(record, old, True, None)

    def test_native_and_direct_confirmation_use_the_snapshot_date(self):
        from datetime import date
        from dinext_dms import release

        for value, expected in (("", c.EFFECTIVE_STATUS), ("2026-12-01", c.EFFECTIVE_STATUS),
                                ("2026-12-02", c.EFFECTIVE_STATUS), ("2026-12-03", c.AWAITING_EFFECTIVE_DATE)):
            with self.subTest(value=value):
                record = frappe._dict(metadata_snapshot=canonical_json({"fields": {c.EFFECTIVE_DATE: value}}))
                with (
                    patch.object(release, "now_datetime", return_value="2026-12-02"),
                    patch.object(release, "getdate", side_effect=lambda d=None: (
                        date.fromisoformat(str(d)) if d else date(2026, 12, 2)
                    )),
                ):
                    release.prepare_confirmation(record)
                self.assertEqual(record.publication_status, expected)
                self.assertEqual(record.workflow_state, c.SUBMITTED)
                self.assertEqual(str(record.effective_date or ""), value)
                self.assertFalse(record.approval_outcome)

    def test_scheduler_commits_other_revisions_even_if_one_transaction_is_lost(self):
        from unittest.mock import Mock
        from dinext_dms import release

        pending, committed = set(), set()
        def process(name):
            if name == "deadlock":
                pending.clear()
                return False
            pending.add(name)
            return True

        def commit():
            committed.update(pending)
            pending.clear()

        db = Mock()
        db.commit.side_effect = commit
        with patch.object(frappe, "get_all", return_value=["first", "deadlock", "last"]), patch.object(
            release, "process_due_revision", side_effect=process
        ), patch.object(frappe, "db", db), patch.object(release, "getdate", return_value="2026-12-02"):
            release.activate_due_revisions()
        self.assertEqual(committed, {"first", "last"})
        self.assertEqual(db.commit.call_count, 3)

    def test_locked_discard_wins_over_stale_worker_selection(self):
        from dinext_dms import release

        parent = frappe._dict({c.WORKING: None, c.EFFECTIVE: "active"})
        discarded = frappe._dict(name="discarded", publication_status=c.WITHDRAWN)
        with patch.object(revisions, "lock_revision", return_value=(parent, discarded)):
            self.assertFalse(release.activate_revision("discarded"))
        self.assertEqual(parent[c.EFFECTIVE], "active")
