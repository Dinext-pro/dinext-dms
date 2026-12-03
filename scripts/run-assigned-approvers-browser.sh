#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 ]]; then
    echo "Usage: bash scripts/run-assigned-approvers-browser.sh BENCH_DIR [CYPRESS_OPTIONS...]" >&2
    exit 2
fi

bench=$(cd -- "$1" && pwd -P)
shift
repo=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
python="$bench/env/bin/python"
fixture="$repo/dinext_dms/tests/assigned_approvers_browser.py"
test -x "$python"
modules=${DINEXT_DMS_CYPRESS_NODE_MODULES:-$bench/apps/frappe/node_modules}
cypress="$modules/.bin/cypress"
test -x "$cypress"
state=$(mktemp -d)
export DINEXT_DMS_ASSIGNED_APPROVERS_BROWSER_BENCH="$bench"
export DINEXT_DMS_ASSIGNED_APPROVERS_BROWSER_STATE="$state/fixture.json"

run_fixture() {
    (cd "$bench/sites" && "$python" "$fixture" "$1" "$state")
}

cleanup() {
    local result=$?
    if ! run_fixture cleanup || ! rmdir -- "$state"; then
        printf 'Synthetic fixture cleanup did not complete. State directory %s\n' "$state" >&2
        if [[ "$result" -eq 0 ]]; then result=1; fi
    fi
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

export NODE_PATH="$modules"
export DEV_SERVER=1
unset CYPRESS_RECORD_KEY
run_fixture seed
cd -- "$repo"
"$cypress" run --project "$repo" --headless --browser electron \
    --spec "$repo/cypress/e2e/assigned_approvers.cy.js" \
    --config "baseUrl=http://localhost:${DINEXT_DMS_BROWSER_PORT:-8000},viewportWidth=1440,viewportHeight=900,defaultCommandTimeout=45000,pageLoadTimeout=90000,responseTimeout=90000,screenshotOnRunFailure=false" \
    "$@"
