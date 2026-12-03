import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET


SCRIPT = Path(__file__).with_name("ci_reports.py")
SUITE = "Managed document search index"
TITLE = "queues a rebuild from the administrator's settings form"
PRIVATE = "SyntheticCookieValuePrivate417"


class TestPublishedReports(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.raw = self.work / "raw"
        self.raw.mkdir()
        self.browser = self.work / "private-browser"
        self.browser.mkdir()
        self.public = self.work / "public"
        self.suite = ET.Element("testsuite", properties=PRIVATE)
        failure = ET.SubElement(self.suite, "testcase", classname=TITLE, name=f"{SUITE} {TITLE}", time="0.75")
        ET.SubElement(failure, "failure", message=f"Cookie: sid={PRIVATE}").text = (
            f"cy.request() failed. Authorization: Bearer {PRIVATE}\n"
            " at Context.eval (webpack:///./cypress/e2e/semantic_rebuild.cy.js:23:9)"
        )
        ET.SubElement(failure, "system-err").text = PRIVATE
        skipped = ET.SubElement(self.suite, "testcase", classname=PRIVATE, name=f"{SUITE} {PRIVATE}", time=PRIVATE)
        ET.SubElement(skipped, "skipped", message=PRIVATE)
        ET.ElementTree(self.suite).write(self.browser / "browser-deadbeef.xml")

    def invoke(self, *args, env=None):
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, env=env)

    def test_published_report_keeps_status_duration_location_and_hides_transport_details(self):
        (self.raw / "worker.log").write_text("Cookie: " + PRIVATE)
        (self.raw / "source-history.json").write_text(json.dumps([{"vote_comment": PRIVATE}]))
        (self.raw / "restored-history.json").write_text(json.dumps([{"vote_comment": PRIVATE}]))
        (self.raw / "app-commits.txt").write_text("frappe " + "a" * 40 + "\nsecret " + PRIVATE + "\n")
        server = ET.Element("testsuite")
        case = ET.SubElement(server, "testcase", classname="dinext_dms.tests.test_search.TestEffectiveSearch",
                             name="test_checksum_mismatch_does_not_enter_the_index", time="1")
        ET.SubElement(case, "system-out").text = PRIVATE
        ET.ElementTree(server).write(self.raw / "server-tests.xml")
        self.invoke("check-browser", self.browser, self.raw / "browser-tests.xml")
        result = self.invoke("publish", self.raw, self.public)
        self.assertEqual(result.returncode, 0, result.stderr)
        files = list(self.public.glob("*"))
        self.assertTrue(files)
        for path in files:
            self.assertNotIn(PRIVATE, path.read_text())
        cases = ET.parse(self.public / "browser-tests.xml").findall(".//testcase")
        self.assertEqual(cases[0].get("name"), TITLE)
        self.assertEqual(cases[0].get("time"), "0.75")
        message = cases[0].find("failure").get("message")
        self.assertIn("cy.request", message)
        self.assertIn("semantic_rebuild.cy.js:23", message)
        self.assertIsNotNone(cases[1].find("skipped"))
        self.assertEqual(ET.parse(self.public / "server-tests.xml").find(".//testcase").get("name"),
                         "test_checksum_mismatch_does_not_enter_the_index")
        evidence = json.loads((self.public / "acceptance.json").read_text())
        self.assertEqual(evidence["app_commits"], {"frappe": "a" * 40})
        self.assertTrue(evidence["history_matches"])

    def test_failed_trace_keeps_only_known_command_names(self):
        from ci_reports import diagnosis
        problem = ET.Element("failure", message="DMS commands: visit > get > click")
        self.assertIn("DMS commands: visit > get > click", diagnosis(problem, None))
        problem.set("message", "DMS commands: visit > private > click")
        self.assertNotIn("DMS commands:", diagnosis(problem, None))

    def test_verification_rejects_a_pending_case_and_a_missing_suite_without_exposing_input(self):
        result = self.invoke("check-browser", self.browser, self.work / "local-report.xml")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("skipped", result.stdout + result.stderr)
        self.assertIn("Missing", result.stdout + result.stderr)
        self.assertNotIn(PRIVATE, result.stdout + result.stderr)
        self.assertEqual(len(ET.parse(self.work / "local-report.xml").findall(".//testcase")), 2)

    def test_all_eight_browser_suites_pass_and_a_single_pending_case_fails(self):
        from ci_reports import BROWSER
        self.assertIn("Document metadata and category overrides", BROWSER)
        self.assertEqual(len(BROWSER), 8)
        suite = ET.Element("testsuite")
        for title in BROWSER:
            case = ET.SubElement(suite, "testcase", name=title + " Regression")
        path = self.browser / "browser-deadbeef.xml"
        output = self.work / "verified.xml"
        ET.ElementTree(suite).write(path)
        ok = self.invoke("check-browser", self.browser, output)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        ET.SubElement(case, "skipped")
        ET.ElementTree(suite).write(path)
        pending = self.invoke("check-browser", self.browser, output)
        self.assertNotEqual(pending.returncode, 0)
        self.assertIn("1 skipped", pending.stdout)
        self.assertNotIn("Missing", pending.stdout)

    def test_early_infrastructure_failure_publishes_only_validated_stage_outcomes(self):
        result = self.invoke("publish", self.raw, self.public, env={
            **os.environ, "DMS_INSTALL_OUTCOME": "failure", "DMS_BROWSER_OUTCOME": PRIVATE,
            "DMS_VERIFY_OUTCOME": "skipped",
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads((self.public / "acceptance.json").read_text())
        self.assertEqual(summary["workflow_stages"], {"install": "failure", "verify": "skipped"})
        self.assertNotIn(PRIVATE, json.dumps(summary))
