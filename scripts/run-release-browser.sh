#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 ]]; then
    echo "Usage: bash scripts/run-release-browser.sh BENCH_DIR [CYPRESS_OPTIONS...]" >&2
    exit 2
fi

bench=$(cd -- "$1" && pwd -P)
shift
repo=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
python="$bench/env/bin/python"
fixture="$repo/dinext_dms/tests/release_browser.py"
modules=${DINEXT_DMS_CYPRESS_NODE_MODULES:-$bench/apps/frappe/node_modules}
cypress="$modules/.bin/cypress"
spec="$repo/cypress/e2e/scheduled_release.cy.js"
test -x "$python"
test -x "$cypress"
test -f "$spec"
state=$(mktemp -d)
export DINEXT_DMS_RELEASE_BROWSER_STATE="$state/fixture.json"
export DINEXT_DMS_RELEASE_BROWSER_BENCH="$bench"

cleanup() {
    if [[ -f "$DINEXT_DMS_RELEASE_BROWSER_STATE" ]]; then
        (cd "$bench/sites" && "$python" "$fixture" end-sessions "$DINEXT_DMS_RELEASE_BROWSER_STATE")
    fi
    rmdir -- "$state"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

export NODE_PATH="$modules"
export DEV_SERVER=1
unset CYPRESS_RECORD_KEY
(cd "$bench/sites" && "$python" "$fixture" seed "$DINEXT_DMS_RELEASE_BROWSER_STATE")
cd -- "$repo"
"$cypress" run --headless --browser electron --project "$repo" \
    --config "baseUrl=http://localhost:${DINEXT_DMS_BROWSER_PORT:-8000},viewportWidth=1440,viewportHeight=900,defaultCommandTimeout=45000,pageLoadTimeout=90000,responseTimeout=90000,screenshotOnRunFailure=false" \
    --spec "$spec" "$@"
