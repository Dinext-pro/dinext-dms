"""Prepare DMS dependencies for disposable acceptance jobs."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


APP = "dinext_dms"
RUNTIME = Path("/home/frappe/dms-ci")
SNAPSHOT = RUNTIME / "dependencies.sql.gz"
RECIPE = RUNTIME / "recipe.json"
REPOSITORY = "ghcr.io/dinext-pro/dinext-dms-ci-bench"
SHARED = "6bfac99263af1a2c8ebcd4c37f179bd49ea58fdc"
APPS = ("frappe", "erpnext", "dinext_common", "document_management")
INPUTS = ("apps.lock", "pyproject.toml", "scripts/install.sh", ".github/ci/dms_bench.py",
          ".github/ci/dms-bench.Dockerfile", ".github/workflows/dms-ci-image.yml")
OPTIONAL_INPUTS = ("setup.py", "setup.cfg", "requirements.txt", "package.json", "yarn.lock")


def key(source):
    files = INPUTS + tuple(path for path in OPTIONAL_INPUTS if (source / path).is_file())
    hashes = {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in files}
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def select(source):
    try:
        proof = json.loads(os.environ.get("DINEXT_DMS_CI_IMAGE", ""))
        image = proof["image"]
        if proof["key"] != key(source) or not re.fullmatch(re.escape(REPOSITORY) + r"@sha256:[0-9a-f]{64}", image):
            return ""
        if subprocess.run(["docker", "manifest", "inspect", image], capture_output=True, timeout=20).returncode == 0:
            return image
    except (KeyError, TypeError, ValueError, OSError, subprocess.TimeoutExpired):
        pass
    return ""


def lock(source):
    catalog = {}
    for line in (source / "apps.lock").read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        app, repository, revision = line.split()
        if app in catalog or not re.fullmatch(r"[a-f0-9]{40}", revision):
            raise ValueError(f"Invalid DMS dependency revision for {app}")
        catalog[app] = {"repository": repository, "ci_sha": revision}
    if list(catalog) != list(APPS):
        raise ValueError("The prepared Bench inputs differ from the DMS installer order")
    return catalog


def prepare(source):
    RUNTIME.mkdir()
    shutil.copytree("/inputs/shared", RUNTIME / "shared")
    sys.path.insert(0, str(RUNTIME / "shared"))
    from bench_tests import Bench
    from common_bench import BENCH, INPUTS, SITE

    bench = Bench(BENCH, INPUTS)
    redis = "redis://127.0.0.1:6379"
    bench.prepare_sources(source, APP, lock(source), [*APPS, APP], settings={
        "redis_cache": redis, "redis_queue": redis, "redis_socketio": redis,
    })
    bench.run("bench", "new-site", SITE, "--db-host", "127.0.0.1", "--db-root-password", "ci",
              "--mariadb-user-host-login-scope", "%", "--admin-password", "ci-dms-admin", "--set-default")
    bench.site("set-config", "enable_parallel_workflow_approval", "True", "--parse")
    bench.install(APPS)
    bench.run("bench", "build", "--apps", ",".join(APPS))
    tools = RUNTIME / "cypress"
    bench.run("npm", "install", "--prefix", tools, "--no-audit", "--no-fund", "cypress@13.17.0")
    bench.run(tools / "node_modules/.bin/cypress", "verify")
    bench.site("backup")
    backups = list((BENCH / "sites" / SITE / "private/backups").glob("*-database.sql.gz"))
    if len(backups) != 1:
        raise RuntimeError("Expected one DMS dependency database backup")
    backups[0].replace(SNAPSHOT)
    RECIPE.write_text(json.dumps({"key": key(source), "apps": lock(source)}))
    shutil.rmtree(INPUTS)
    shutil.rmtree("/tmp/ci-package-downloads", ignore_errors=True)


def restore(source):
    sys.path.insert(0, str(RUNTIME / "shared"))
    from bench_tests import Bench
    from common_bench import BENCH, INPUTS, candidate_sha

    catalog = lock(source)
    if json.loads(RECIPE.read_text()) != {"key": key(source), "apps": catalog}:
        raise RuntimeError("The prepared Bench does not match the DMS installer inputs")
    bench = Bench(BENCH, INPUTS)
    checkout = BENCH / "apps" / APP
    revision = candidate_sha(source)
    bench.run("git", "-c", f"safe.directory={source}", "fetch", "--no-tags", "--depth=1", source, "HEAD", cwd=checkout)
    bench.run("git", "checkout", "--detach", revision, cwd=checkout)
    for name in APPS:
        current = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=BENCH / "apps" / name, text=True).strip()
        if current != catalog[name]["ci_sha"]:
            raise RuntimeError(f"The prepared DMS dependency {name} has an unexpected revision")
    bench.site("restore", SNAPSHOT, "--db-root-password", "ci", "--force")
    bench.install((APP,))
    bench.finish_setup(app=APP)
    return bench


def main():
    operation, root, *args = sys.argv[1:]
    source = Path(root).resolve()
    if operation == "key":
        print(key(source))
        return
    if operation == "pins":
        print(f"shared={SHARED}")
        return
    if operation == "select":
        print(f"image={select(source)}")
        return
    if os.environ.get("CI") != "true" or os.environ.get("DINEXT_DEPLOY_ENABLED") != "false":
        raise RuntimeError("A prepared DMS Bench requires disposable CI")
    subprocess.run(["mariadb", "-h", "127.0.0.1", "-u", "root", "-e",
                    "SET GLOBAL character_set_server='utf8mb4'; SET GLOBAL collation_server='utf8mb4_unicode_ci';"],
                   env=os.environ | {"MYSQL_PWD": "ci"}, check=True)
    if operation == "prepare":
        prepare(source)
        return
    if operation not in {"restore", "run"}:
        raise SystemExit("Unknown operation for the prepared DMS Bench")
    bench = restore(source)
    if operation == "run":
        os.environ["DINEXT_DMS_CYPRESS_NODE_MODULES"] = str(RUNTIME / "cypress/node_modules")
        bench.run("bash", source / ".github/ci/verify-browser-profile.sh", bench.path, args[0], cwd=source)


if __name__ == "__main__":
    main()
