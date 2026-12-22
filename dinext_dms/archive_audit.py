"""Include privately stored versions in the native archive audit."""

import frappe
from dinext_common.overrides.scheduled_job_type import DinextScheduledJobType
from document_management.frappe_document_management.utils import archive_sanity

from dinext_dms import constants as c
from dinext_dms.versions import attachment_url, version_filters

_NATIVE_WEEKLY_AUDIT = f"{archive_sanity.__name__}.scheduled_archive_sanity_check"


def _private_version_report(report):
    # The pinned audit counts every Document Version before running provider
    # checks. Its storage checks expect real File URLs for those rows.
    parents = set(frappe.get_all(c.DOCUMENT, filters={c.OWNER_FIELD: c.PROVIDER}, pluck="name"))
    versions = {
        row.name: row.parent for row in frappe.get_all(c.VERSION, filters=version_filters(), fields=["name", "parent"])
    }
    duplicate_versions = set()
    issues = []
    for issue in report["issues"]:
        version = issue.get("version")
        code = issue["code"]
        if code == "orphaned_version" and version in versions:
            duplicate_versions.add(version)
        if versions.get(version) in parents:
            if code in {"orphaned_version", "completed_ocr_empty"}:
                continue
            if code in {"original_missing", "preview_missing", "file_record_missing"} and issue.get("file_url") in {
                attachment_url(version, "original"), attachment_url(version, "preview"),
            }:
                continue
        issues.append(issue)
    return {
        **report,
        "versions_checked": report["versions_checked"] - len(duplicate_versions),
        "issues": issues,
        "counts": {severity: sum(issue["severity"] == severity for issue in issues) for severity in report["counts"]},
        "ok": not issues,
    }


@frappe.whitelist()
def run_document_archive_sanity_check():
    return _private_version_report(archive_sanity.run_document_archive_sanity_check())


def scheduled_archive_sanity_check():
    report = _private_version_report(archive_sanity.check_document_archive())
    if report["issues"]:
        frappe.log_error(
            title="Document Archive Sanity Check",
            message=frappe.as_json({
                **report,
                "issues": report["issues"][:100],
                "issues_truncated": max(len(report["issues"]) - 100, 0),
            }, indent=2),
        )


class ArchiveAuditScheduledJobType(DinextScheduledJobType):
    def execute(self):
        method = self.method
        if self.server_script or method != _NATIVE_WEEKLY_AUDIT:
            return super().execute()
        self.method = f"{__name__}.scheduled_archive_sanity_check"
        try:
            return super().execute()
        finally:
            self.method = method
