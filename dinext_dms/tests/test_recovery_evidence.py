"""Recovery evidence for a sealed revision and an unfinished approval round."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import constants as c, integrity
from dinext_dms.tests import recovery_case


class TestRecoveryEvidence(FrappeTestCase):
    def test_lost_comment_changes_the_manifest_and_expired_receipts_do_not(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        case = recovery_case.prepare()
        evidence = integrity.recovery_manifest([case["document"]])
        tasks = evidence[0]["tasks"]
        partial = next(t for t in tasks if t["reference_name"] == case["new"] and t["approver"] == recovery_case.REVIEWER_1 and t["status"] == "Completed")
        self.assertEqual((partial["performed_by"], partial["performed_as"], partial["vote_comment"]),
                         (case["partial_performer"], recovery_case.REVIEWER_1, recovery_case.COMMENT))
        self.assertTrue(any(r["revision"] == case["old"] for r in evidence[0]["references"]))
        self.assertEqual(len(evidence[0]["versions"]), 2)
        frappe.db.delete("Workflow Request Receipt", {"name": case["partial_receipt"]})
        self.assertEqual(integrity.recovery_manifest([case["document"]]), evidence)
        frappe.db.set_value("Workflow Task", partial["name"], "vote_comment", "")
        self.assertNotEqual(integrity.recovery_manifest([case["document"]]), evidence)

    def test_only_system_manager_can_collect_decision_evidence(self):
        frappe.set_user(recovery_case.REVIEWER_1)
        self.addCleanup(frappe.set_user, "Administrator")
        # only_for bypasses role checks inside the Frappe test runner.
        with patch.dict(frappe.flags, in_test=False), self.assertRaises(frappe.PermissionError):
            integrity.recovery_manifest([])
