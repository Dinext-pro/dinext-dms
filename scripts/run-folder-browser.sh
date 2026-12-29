#!/usr/bin/env bash
set -euo pipefail
umask 077

bench=$(cd -- "${1:?Usage: run-folder-browser.sh BENCH_DIR [CYPRESS_OPTIONS...]}" && pwd -P)
shift
repo=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
modules=${DINEXT_DMS_CYPRESS_NODE_MODULES:-$bench/apps/frappe/node_modules}
case "${DINEXT_DMS_FOLDER_SUITES:-all}" in
    all) specs=(folder_catalog folder_actions scoped_access folder_views) ;;
    catalog) specs=(folder_catalog) ;;
    actions) specs=(folder_actions scoped_access) ;;
    access) specs=(scoped_access) ;;
    views) specs=(folder_views) ;;
    *) printf 'Unknown DMS folder test group\n' >&2; exit 2 ;;
esac
state=$(mktemp -d)
manifest=$state/sessions.json
fixture="$repo/dinext_dms/tests/folder_browser.py"
run_fixture() { (cd "$bench/sites" && "$bench/env/bin/python" "$fixture" "$1" "$manifest"); }
cleanup() {
    run_fixture close
    rmdir -- "$state"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

run_fixture seed
export DINEXT_DMS_BROWSER_FIXTURE="$manifest" NODE_PATH="$modules" DEV_SERVER=1
unset CYPRESS_RECORD_KEY
cd -- "$repo"
config="baseUrl=http://localhost:${DINEXT_DMS_BROWSER_PORT:-8000},viewportWidth=1440,viewportHeight=900,defaultCommandTimeout=60000,pageLoadTimeout=90000,responseTimeout=90000,screenshotOnRunFailure=false,trashAssetsBeforeRuns=false"
status=0
for spec in "${specs[@]}"; do
    "$modules/.bin/cypress" run --headless --browser electron --project "$repo" \
        --config "$config" "$@" --spec "cypress/e2e/$spec.cy.js" || status=1
done
exit "$status"
