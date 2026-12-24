"""Split the DMS server checks while keeping Frappe's discovery and fixtures."""

import sys
from unittest import TestSuite

import frappe
from frappe import test_runner


FIRST_GROUP = {"test_dms_integration.py", "test_console.py", "test_assigned_approval_workflow.py", "test_folders.py"}


def main():
    site, group, report = sys.argv[1:]
    if group not in {"0", "1"}:
        raise SystemExit("Unknown DMS server test group")
    original = test_runner._add_test

    def add_selected(app, path, filename, verbose, test_suite=None):
        module_suite = TestSuite()
        original(app, path, filename, verbose, module_suite)
        if (filename in FIRST_GROUP) == (group == "0"):
            test_suite.addTest(module_suite)

    frappe.init(site)
    frappe.flags.skip_test_records = False
    test_runner._add_test = add_selected
    try:
        result = test_runner.main(site=site, app="dinext_dms", junit_xml_output=report)
    finally:
        test_runner._add_test = original
    if not result.wasSuccessful() or not result.testsRun:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
