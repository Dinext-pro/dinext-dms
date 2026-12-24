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

    def test_verification_requires_all_layout_suites(self):
        result = self.invoke("check-browser", self.browser, self.work / "layout-missing.xml")
        self.assertNotEqual(result.returncode, 0)
        for missing in (
            "Document thumbnails in Grid View",
            "Adaptive Grid View layout",
            "DMS sidebar width",
            "DMS saved view preferences",
        ):
            self.assertIn(missing, result.stdout)

    def complete_browser_suite(self):
        from ci_reports import BROWSER, REQUIRED_CASE_SUITES, browser_case_titles
        self.assertIn("Document metadata and category overrides", BROWSER)
        suite = ET.Element("testsuite")
        for title, spec in BROWSER.items():
            cases = browser_case_titles(title, spec) if title in REQUIRED_CASE_SUITES else ["Regression"]
            for case_name in cases:
                ET.SubElement(suite, "testcase", name=f"{title} {case_name}")
        return suite

    def test_all_browser_suites_pass_and_a_single_pending_case_fails(self):
        suite = self.complete_browser_suite()
        case = suite[-1]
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

    def test_assembly_requires_every_report_from_the_current_revision(self):
        from ci_reports import BROWSER_PROFILES, EVIDENCE, SERVER_PROFILES

        sha = "a" * 40
        commits = dict.fromkeys(("frappe", "erpnext", "dinext_common", "document_management", "dinext_dms"), sha)
        stages = dict.fromkeys(("dependencies", "install", "upgrade", "verify", "browser_dependencies", "browser"), "success")
        evidence = {"app_commits": commits, "workflow_stages": stages, "browser_stages": [],
                    "evidence_sha256": dict.fromkeys(EVIDENCE, "b" * 64), "original_matches": True, "history_matches": True}
        recovery = self.raw / "dms-evidence-recovery"
        recovery.mkdir()
        (recovery / "acceptance.json").write_text(json.dumps(evidence))
        for profile in SERVER_PROFILES:
            server_group = self.raw / f"dms-evidence-{profile}"
            server_group.mkdir()
            (server_group / "acceptance.json").write_text(json.dumps(evidence))
            server = ET.Element("testsuite")
            ET.SubElement(server, "testcase", name="Example")
            ET.ElementTree(server).write(server_group / "server-tests.xml")

        browser = list(self.complete_browser_suite())
        for index, profile in enumerate(BROWSER_PROFILES):
            directory = self.raw / f"dms-evidence-{profile}"
            directory.mkdir()
            (directory / "acceptance.json").write_text(json.dumps(evidence))
            suite = ET.Element("testsuite")
            suite.extend(browser[index::len(BROWSER_PROFILES)])
            ET.ElementTree(suite).write(directory / "browser-tests.xml")

        env = os.environ | {"GITHUB_SHA": sha}
        result = self.invoke("assemble", self.raw, self.public, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(list(ET.parse(self.public / "browser-tests.xml").iter("testcase"))), len(browser))
        self.assertEqual(len(list(ET.parse(self.public / "server-tests.xml").iter("testcase"))), len(SERVER_PROFILES))
        stale = evidence | {"app_commits": commits | {"dinext_dms": "c" * 40}}
        (directory / "acceptance.json").write_text(json.dumps(stale))
        stale_result = self.invoke("assemble", self.raw, self.public, env=env)
        self.assertNotEqual(stale_result.returncode, 0)
        self.assertIn("revisions differ", stale_result.stderr)
        (directory / "acceptance.json").write_text(json.dumps(evidence))
        (directory / "browser-tests.xml").unlink()
        missing_result = self.invoke("assemble", self.raw, self.public, env=env)
        self.assertNotEqual(missing_result.returncode, 0)

    def test_required_browser_reports_require_each_source_case_once(self):
        groups_and_cases = {
            "Folder browsing in the native DMS console":
                "sorts real folder pages, retries a failed page and discards an old append after leaving the folder",
            "Document thumbnails in Grid View":
                "shows page one of the displayed revision in both themes",
            "Adaptive Grid View layout":
                "fits two phone columns and four tablet columns through the viewport breakpoints",
            "DMS sidebar width":
                "sets the exact 30–70% keyboard limits in List Cards and Table View",
            "DMS saved view preferences":
                "blocks a remembered view with unavailable filters and forgets a missing view",
        }
        path = self.browser / "browser-deadbeef.xml"
        output = self.work / "verified.xml"
        for group, title in groups_and_cases.items():
            for copies in (0, 2):
                with self.subTest(group=group, copies=copies):
                    suite = self.complete_browser_suite()
                    case = next(item for item in suite if item.get("name") == f"{group} {title}")
                    suite.remove(case)
                    for _ in range(copies):
                        ET.SubElement(suite, "testcase", case.attrib)
                    ET.ElementTree(suite).write(path)
                    result = self.invoke("check-browser", self.browser, output)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"Incomplete or repeated browser cases: {group}", result.stdout)

    def test_required_browser_reports_preserve_safe_case_names_and_locations(self):
        from ci_reports import REQUIRED_CASE_SUITES, browser_case_titles
        for index, (group, spec) in enumerate(REQUIRED_CASE_SUITES.items()):
            suite = ET.Element("testsuite")
            name = browser_case_titles(group, spec)[0]
            case = ET.SubElement(suite, "testcase", name=f"{group} {name}", classname=PRIVATE)
            ET.SubElement(case, "failure", message=f"Cookie: sid={PRIVATE}").text = f"{spec}.cy.js:37:8"
            ET.ElementTree(suite).write(self.browser / f"browser-required-{index}.xml")
        output = self.raw / "browser-tests.xml"
        self.invoke("check-browser", self.browser, output)
        result = self.invoke("publish", self.raw, self.public)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.public / "browser-tests.xml"
        self.assertNotIn(PRIVATE, path.read_text())
        cases = {case.get("classname"): case for case in ET.parse(path).findall(".//testcase")}
        for group, spec in REQUIRED_CASE_SUITES.items():
            case = cases[group]
            self.assertEqual(case.get("name"), browser_case_titles(group, spec)[0])
            self.assertIn(f"cypress/e2e/{spec}.cy.js:37", case.find("failure").get("message").replace("\\", "/"))

    def test_browser_reports_keep_parameterized_titles(self):
        examples = {
            "Installed Document providers": "opens the native Document from the Desk list route",
            "Assigned approvers for managed Document revisions":
                "keeps edits across tabs after a conflict on 390px dark Desk",
        }
        suite = ET.Element("testsuite")
        for group, name in examples.items():
            ET.SubElement(suite, "testcase", name=f"{group} {name}")
        ET.ElementTree(suite).write(self.browser / "browser-parameterized.xml")
        output = self.work / "parameterized.xml"
        self.invoke("check-browser", self.browser, output)
        cases = {case.get("classname"): case.get("name") for case in ET.parse(output).findall(".//testcase")}
        self.assertEqual({group: cases[group] for group in examples}, examples)

    def test_early_infrastructure_failure_publishes_only_validated_stage_outcomes(self):
        result = self.invoke("publish", self.raw, self.public, env={
            **{key: value for key, value in os.environ.items() if not key.startswith("DMS_")},
            "DMS_INSTALL_OUTCOME": "failure", "DMS_BROWSER_OUTCOME": PRIVATE,
            "DMS_VERIFY_OUTCOME": "skipped",
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads((self.public / "acceptance.json").read_text())
        self.assertEqual(summary["workflow_stages"], {"install": "failure", "verify": "skipped"})
        self.assertNotIn(PRIVATE, json.dumps(summary))
