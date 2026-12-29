"""Build shareable acceptance reports from the runner's private output."""

import hashlib
import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[2]
REQUIRED_CASE_SUITES = {
    "Folder browsing in the native DMS console": "folder_catalog",
    "Folder and document actions in the native DMS console": "folder_actions",
    "Scoped folder permissions and Desk files": "scoped_access",
    "Folder views and delegated access in the native DMS console": "folder_views",
    "Tags on managed Documents": "native_tags",
    "Document thumbnails in Grid View": "grid_thumbnails",
    "Adaptive Grid View layout": "grid_thumbnails",
    "DMS sidebar width": "sidebar_resize",
    "Infinite scrolling in the DMS console": "document_infinite_scroll",
    "DMS saved view preferences": "saved_view_preferences",
    "DMS revision workflow diagram": "workflow_diagram",
    "Document revision author": "revision_author",
    "Desk revision links in the DMS console": "revision_navigation",
    "DMS revision checklists": "revision_checklists",
}
BROWSER = {
    "DXF and GLB previews in the DMS console": "preview_viewers",
    "Installed Document providers": "installed_providers",
    "Document Management app launcher": "apps_launcher",
    **REQUIRED_CASE_SUITES,
    "Document tags in the DMS console": "grid_thumbnails",
    "Workflow help in the DMS sidebar": "sidebar_workflow_help",
    "Workspace loading after visiting Document Management Console": "workspace_skeleton",
    "Configured acknowledgment in the Documents console": "configured_acknowledgment",
    "DMS access without primary record read permission": "primary_context_access",
    "Managed document search index": "semantic_rebuild",
    "Dinext AI diagnostics": "ai_system_health",
    "Related documents on a custom form": "custom_form_documents",
    "Document metadata and category overrides": "document_metadata_layout",
    "DMS Russian localization": "localization",
    "Assigned approvers for managed Document revisions": "assigned_approvers",
    "Configurable approval and effective date on managed Document editions": "scheduled_release",
}
# The other case titles are literal strings in their specs.
PARAMETERIZED_TITLES = {
    "Infinite scrolling in the DMS console": {
        f"loads each list using a server batch size of {size}" for size in (25, 10)
    },
    "Installed Document providers": {
        f"opens the {kind} Document from the Desk list route" for kind in ("native", "managed")
    },
    "Assigned approvers for managed Document revisions": {
        f"keeps edits across tabs after a conflict on {width}px {theme} Desk"
        for width, theme in ((1440, "light"), (390, "dark"))
    },
}
STAGES = ("fixtures", "catalog", "folders", "assigned-approvers", "release", "cleanup")
OPERATIONS = ("request", "visit", "session", "get", "contains", "click", "type", "wait", "intercept", "task", "should")
EVIDENCE = ("source-original", "restored-original", "source-history", "restored-history", "recovery", "resumed",
            "concurrent", "activation-race")
BROWSER_PROFILES = ("catalog-0", "catalog-1", "catalog-2", "folders-catalog", "folders-actions", "folders-views",
                    "assigned-approvers", "release")
SERVER_PROFILES = ("server-0", "server-1")


@lru_cache(maxsize=256)
def source(path):
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def identity(case, kind, number):
    name = case.get("name", "")
    fallback = f"Case {number}"
    if kind == "browser":
        for suite, spec in BROWSER.items():
            if name.startswith(suite + " "):
                title = name[len(suite) + 1:]
            elif case.get("classname") == suite:
                title = name
            else:
                continue
            path = ROOT / "cypress/e2e" / (spec + ".cy.js")
            if (title in PARAMETERIZED_TITLES.get(suite, ())
                    or (title and "\n" not in title and f'"{title}"' in source(path))):
                return suite, title, path
            return suite, fallback, path
    else:
        module, _, cls = case.get("classname", "").rpartition(".")
        if re.fullmatch(r"dinext_dms(?:\.[A-Za-z_]\w*)+", module):
            path = ROOT.joinpath(*module.split(".")).with_suffix(".py")
            method = re.match(r"(test_\w+)\b", name)
            if (method and re.fullmatch(r"\w+", cls) and f"class {cls}(" in source(path)
                    and f"def {method[1]}(" in source(path)):
                return f"{module}.{cls}", method[1], path
    return f"Other {kind} tests", fallback, None


def diagnosis(problem, path):
    # Error messages and stacks may contain whole HTTP exchanges. Only reconstruct
    # recognized operation names and coordinates in a known repository source file.
    info = ["Test " + {"skipped": "skipped", "error": "error", "failure": "failed"}[problem.tag]]
    raw = (problem.get("message") or "") + "\n" + (problem.text or "")
    reasons = (
        ("covered by another element", "target covered"),
        ("this element is not visible", "target hidden"),
        ("element was detached", "target detached"),
        ("Expected to find element", "selector missing"),
        ("No request ever occurred", "request did not start"),
        ("No response ever occurred", "response did not arrive"),
    )
    raw_lower = raw.casefold()
    for pattern, reason in reasons:
        if pattern.casefold() in raw_lower:
            info.append(reason)
            break
    operation = re.search(r"\bcy\.(" + "|".join(OPERATIONS) + r")\b", raw)
    if operation:
        info.append("cy." + operation[1])
    trace = re.search(r"\bDMS commands: ([a-z]+(?: > [a-z]+){0,19})", raw)
    if trace and all(op in OPERATIONS for op in trace[1].split(" > ")):
        info.append("DMS commands: " + trace[1])
    if path:
        match = re.search(re.escape(path.name) + r'(?::|", line )(\d{1,6})\b', raw)
        if match:
            info.append(f"{path.relative_to(ROOT)}:{match[1]}")
    return " | ".join(info)


def write_junit(paths, output, kind):
    suite = ET.Element("testsuite", name=f"Dinext DMS {kind}")
    for path in paths:
        try:
            cases = ET.parse(path).iter("testcase")
        except (ET.ParseError, OSError):
            case = ET.SubElement(suite, "testcase", name="Read JUnit report", classname=kind, time="0")
            ET.SubElement(case, "error", message="JUnit report could not be read")
            continue
        for item in cases:
            group, name, source_file = identity(item, kind, len(suite) + 1)
            duration = item.get("time", "0")
            duration = duration if re.fullmatch(r"\d{1,8}(?:\.\d{1,9})?", duration) else "0"
            case = ET.SubElement(suite, "testcase", name=name, classname=group, time=duration)
            for status in ("failure", "error", "skipped"):
                problem = item.find(status)
                if problem is not None:
                    ET.SubElement(case, status, message=diagnosis(problem, source_file))
                    break
    suite.set("tests", str(len(suite)))
    for tag, label in (("failure", "failures"), ("error", "errors"), ("skipped", "skipped")):
        suite.set(label, str(len(suite.findall("testcase/" + tag))))
    suite.set("time", f"{sum(float(c.get('time')) for c in suite):.3f}")
    ET.indent(suite)
    ET.ElementTree(suite).write(output, encoding="utf-8", xml_declaration=True)
    return suite


def browser_case_titles(group, spec):
    path = ROOT / "cypress/e2e" / (spec + ".cy.js")
    pattern = rf'^describe\("{re.escape(group)}",[^\n]*\n(.*?)^\}}\);'
    match = re.search(pattern, source(path), re.MULTILINE | re.DOTALL)
    if not match:
        return []
    literal_titles = re.findall(r'^\s+it\("([^"\n]+)",', match[1], re.MULTILINE)
    return literal_titles + sorted(PARAMETERIZED_TITLES.get(group, ()))


def unsuccessful(suite):
    return [case for case in suite if len(case)]


def check_browser(suite):
    missing = BROWSER.keys() - {case.get("classname") for case in suite}
    if missing:
        print("Missing browser suites: " + ", ".join(sorted(missing)))
    incomplete = []
    for group, spec in REQUIRED_CASE_SUITES.items():
        expected = browser_case_titles(group, spec)
        actual = [case.get("name") for case in suite if case.get("classname") == group]
        if not expected or sorted(expected) != sorted(actual):
            incomplete.append(group)
    if incomplete:
        print("Incomplete or repeated browser cases: " + ", ".join(incomplete))
    print(f"{len(suite)} browser tests, {suite.get('failures')} failed, "
          f"{suite.get('errors')} errors, {suite.get('skipped')} skipped")
    failing = unsuccessful(suite)
    for case in failing:
        print(f"{case.get('classname')} / {case.get('name')} | {case[0].get('message')}")
    return bool(not len(suite) or missing or incomplete or failing)


def publish(raw, destination):
    destination.mkdir(parents=True, exist_ok=True)
    if (raw / "browser-tests.xml").is_file():
        write_junit([raw / "browser-tests.xml"], destination / "browser-tests.xml", "browser")
    if (raw / "server-tests.xml").is_file():
        write_junit([raw / "server-tests.xml"], destination / "server-tests.xml", "server")

    summary = {"app_commits": {}, "evidence_sha256": {}, "browser_stages": []}
    summary["workflow_stages"] = {}
    for stage in ("dependencies", "install", "upgrade", "verify", "browser_dependencies", "browser", "prepared"):
        outcome = os.getenv(f"DMS_{stage.upper()}_OUTCOME")
        if outcome in {"success", "failure", "skipped", "cancelled"}:
            summary["workflow_stages"][stage] = outcome
    revisions = raw / "app-commits.txt"
    if revisions.is_file():
        for line in revisions.read_text().splitlines():
            match = re.fullmatch(r"(frappe|erpnext|dinext_common|document_management|dinext_dms) ([a-f0-9]{40})", line)
            if match:
                summary["app_commits"][match[1]] = match[2]
    for name in EVIDENCE:
        evidence = raw / (name + ".json")
        if evidence.is_file():
            content = evidence.read_bytes()
            try:
                json.loads(content)
            except (ValueError, UnicodeDecodeError):
                continue
            summary["evidence_sha256"][name] = hashlib.sha256(content).hexdigest()
    for label in ("original", "history"):
        digests = summary["evidence_sha256"]
        if {f"source-{label}", f"restored-{label}"} <= digests.keys():
            summary[f"{label}_matches"] = digests[f"source-{label}"] == digests[f"restored-{label}"]
    stages = raw / "browser-stages.tsv"
    if stages.is_file():
        for line in stages.read_text().splitlines():
            fields = line.split("\t")
            if (len(fields) == 3 and fields[0] in STAGES and re.fullmatch(r"\d{1,3}", fields[1])
                    and re.fullmatch(r"\d{1,7}", fields[2])):
                summary["browser_stages"].append({"name": fields[0], "exit_code": int(fields[1]),
                                                  "duration_seconds": int(fields[2])})
    (destination / "acceptance.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def assemble(groups, destination, sha):
    destination.mkdir(parents=True, exist_ok=True)
    recovery = groups / "dms-evidence-recovery"
    summary = json.loads((recovery / "acceptance.json").read_text())
    commits = summary["app_commits"]
    if commits.get("dinext_dms") != sha or len(commits) != 5:
        raise ValueError("Recovery did not test the current DMS revision and its four dependencies")
    if not summary.get("original_matches") or not summary.get("history_matches"):
        raise ValueError("Recovery evidence is incomplete")
    stages = summary["workflow_stages"]
    if any(stages.get(name) != "success" for name in ("dependencies", "install", "upgrade", "verify")):
        raise ValueError("One or more DMS installation and recovery stages failed")
    server_reports = []
    for profile in SERVER_PROFILES:
        group = groups / f"dms-evidence-{profile}"
        evidence = json.loads((group / "acceptance.json").read_text())
        server_stages = evidence["workflow_stages"]
        server_passed = "success" in (server_stages.get("verify"), server_stages.get("prepared"))
        if evidence["app_commits"] != commits or not server_passed:
            raise ValueError(f"{profile} evidence did not verify the current DMS revision")
        report = group / "server-tests.xml"
        cases = list(ET.parse(report).iter("testcase"))
        if not cases or any(len(case) for case in cases):
            raise ValueError(f"Missing or unsuccessful tests in {profile}")
        server_reports.append(report)
    write_junit(server_reports, destination / "server-tests.xml", "server")

    reports = []
    for profile in BROWSER_PROFILES:
        group = groups / f"dms-evidence-{profile}"
        evidence = json.loads((group / "acceptance.json").read_text())
        if evidence["app_commits"] != commits:
            raise ValueError(f"DMS revisions differ in the {profile} profile")
        ran = evidence["workflow_stages"]
        required = ("prepared",) if ran.get("prepared") in {"success", "failure"} else (
            "dependencies", "install", "browser_dependencies", "browser"
        )
        for stage in required:
            if ran.get(stage) != "success":
                raise ValueError(f"Missing or unsuccessful {stage} stage in the {profile} profile")
        stages.update({stage: "success" for stage in required})
        summary["browser_stages"].extend(evidence["browser_stages"])
        summary["evidence_sha256"].update(evidence["evidence_sha256"])
        reports.append(group / "browser-tests.xml")
    if not set(EVIDENCE) <= summary["evidence_sha256"].keys():
        raise ValueError("Missing concurrent operation or recovery evidence")
    suite = write_junit(reports, destination / "browser-tests.xml", "browser")
    if check_browser(suite):
        raise ValueError("Missing or unsuccessful DMS browser tests")
    (destination / "acceptance.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    action, raw, destination = sys.argv[1:]
    if action in {"check-browser", "collect-browser"}:
        suite = write_junit(sorted(Path(raw).glob("browser-*.xml")), Path(destination), "browser")
        sys.exit(check_browser(suite) if action == "check-browser" else bool(not len(suite) or unsuccessful(suite)))
    if action == "publish":
        publish(Path(raw), Path(destination))
    elif action == "assemble":
        assemble(Path(raw), Path(destination), os.environ["GITHUB_SHA"])
    else:
        sys.exit("Use check-browser, collect-browser, publish or assemble")
