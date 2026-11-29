#!/usr/bin/env bash
set -euo pipefail

cd "$1"
site=ci.test
url=http://localhost:8000
results="$RUNNER_TEMP/dms-install-results"
junit="$results/ui-tests.xml"
mkdir -p "$results"

wait_for_site() {
    for _ in {1..60}; do
        if ! kill -0 "$server_pid" 2>/dev/null; then
            break
        fi
        if curl --fail --silent --max-time 2 "$url/api/method/ping" | jq -e '.message == "pong"' >/dev/null; then
            return
        fi
        sleep 1
    done
    echo "The DMS Cypress site did not start. See cypress-web.log." >&2
    return 1
}

bench --site "$site" set-config host_name "$url"
password=$(python -c 'import secrets; print(secrets.token_urlsafe(24))')
fixture=$(bench --site "$site" execute dinext_dms.tests.fixtures.seed_workflow_diagram_scenario \
    --kwargs "$(jq -nc --arg password "$password" '{password: $password}')")
fixture=$(jq -ce 'select(.document and .revision and .reviewer)' <<< "$fixture")

setsid env DEV_SERVER=1 bench --site "$site" serve --port 8000 --noreload > "$results/cypress-web.log" 2>&1 &
server_pid=$!
trap 'kill -- "-$server_pid" 2>/dev/null || true; wait "$server_pid" 2>/dev/null || true' EXIT
wait_for_site

rm -f -- "$junit"
CYPRESS_dmsWorkflowDiagram="$fixture" CYPRESS_dmsPassword="$password" \
    CYPRESS_screenshotsFolder="$results/screenshots" \
    xvfb-run -a bench --site "$site" run-ui-tests dinext_dms --headless --browser electron \
    --spec cypress/e2e/workflow_diagram.cy.js --reporter junit \
    --reporter-options "mochaFile=$junit" |& tee "$results/cypress.log"

python - "$junit" <<'PY'
import sys
from xml.etree import ElementTree

cases = ElementTree.parse(sys.argv[1]).findall(".//testcase")
if not cases:
    raise SystemExit("No DMS Cypress scenarios ran")
failed = [case.get("name") for case in cases if any(case.find(tag) is not None for tag in ("failure", "error", "skipped"))]
if failed:
    raise SystemExit("DMS Cypress scenarios failed or were skipped: " + ", ".join(failed))
print(f"All {len(cases)} DMS Cypress scenarios passed")
PY
