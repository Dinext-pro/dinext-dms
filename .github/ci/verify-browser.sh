#!/usr/bin/env bash
set -euo pipefail
umask 077
bench_dir=$(cd -- "$1" && pwd -P)
results=$(realpath -m -- "$2")
profile=${3:-all}
case "$profile" in
    all|catalog-0|catalog-1|catalog-2|folders|folders-catalog|folders-actions|folders-views|assigned-approvers|release) ;;
    *) printf 'Unknown DMS browser profile: %s\n' "$profile" >&2; exit 2 ;;
esac
repo=$(cd -- "$(dirname -- "$0")/../.." && pwd -P)
modules=${DINEXT_DMS_CYPRESS_NODE_MODULES:-$bench_dir/apps/frappe/node_modules}
export NODE_PATH="$modules"
export DEV_SERVER=1
export ELECTRON_EXTRA_LAUNCH_ARGS="${ELECTRON_EXTRA_LAUNCH_ARGS:-} --use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader"
unset CYPRESS_RECORD_KEY
port=${DINEXT_DMS_BROWSER_PORT:-8000}
if [[ ! $port =~ ^[1-9][0-9]{0,4}$ ]] || ((port > 65535)); then
    printf 'DINEXT_DMS_BROWSER_PORT must be a TCP port between 1 and 65535.\n' >&2
    exit 2
fi
state=$(mktemp -d)
raw=$(mktemp -d -t dinext-dms-browser-XXXXXXXX)
mkdir -p "$results"
: > "$results/browser-stages.tsv"
fixture="$repo/dinext_dms/tests/acceptance_browser.py"

run_fixture() { (cd "$bench_dir/sites" && "$bench_dir/env/bin/python" "$fixture" "$1" "$state/session.json"); }

stage() {
    local name=$1 start=$SECONDS code=0
    shift
    printf 'Running %s\n' "$name"
    "$@" > "$raw/$name.log" 2>&1 || code=$?
    printf '%s\t%d\t%d\n' "$name" "$code" "$((SECONDS - start))" >> "$results/browser-stages.tsv"
    return "$code"
}

cleanup() {
    local status=$?
    stage cleanup run_fixture close || status=1
    rmdir -- "$state" || status=1
    local report_command=collect-browser
    [[ "$profile" != all ]] || report_command=check-browser
    python3 "$repo/.github/ci/ci_reports.py" "$report_command" "$raw" "$results/browser-tests.xml" || status=1
    if ((status)); then printf 'Private browser diagnostics: %s\n' "$raw" >&2; fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
cd "$repo"
report=(--reporter junit --reporter-options "mochaFile=$raw/browser-[hash].xml,toConsole=false,includePending=true")
ui_config="baseUrl=http://localhost:$port,viewportWidth=1440,viewportHeight=900,defaultCommandTimeout=45000,pageLoadTimeout=90000,responseTimeout=90000,screenshotOnRunFailure=false,video=false"
catalog_specs=(
    cypress/e2e/installed_providers.cy.js
    cypress/e2e/native_tags.cy.js
    cypress/e2e/original_preview.cy.js
    cypress/e2e/preview_viewers.cy.js
    cypress/e2e/apps_launcher.cy.js
    cypress/e2e/sidebar_workflow_help.cy.js
    cypress/e2e/workflow_requests.cy.js
    cypress/e2e/required_workflow_tasks.cy.js
    cypress/e2e/workflow_diagram.cy.js
    cypress/e2e/workspace_skeleton.cy.js
    cypress/e2e/configured_acknowledgment.cy.js
    cypress/e2e/primary_context_access.cy.js
    cypress/e2e/ai_system_health.cy.js
    cypress/e2e/custom_form_documents.cy.js
    cypress/e2e/semantic_rebuild.cy.js
    cypress/e2e/document_metadata_layout.cy.js
    cypress/e2e/revision_author.cy.js
    cypress/e2e/revision_navigation.cy.js
    cypress/e2e/revision_checklists.cy.js
    cypress/e2e/localization.cy.js
    cypress/e2e/grid_thumbnails.cy.js
    cypress/e2e/document_infinite_scroll.cy.js
    cypress/e2e/sidebar_resize.cy.js
    cypress/e2e/saved_view_preferences.cy.js
)
selected_specs=("${catalog_specs[@]}")
if [[ "$profile" = catalog-* ]]; then
    selected_specs=()
    for (( index=${profile#catalog-}; index<${#catalog_specs[@]}; index+=3 )); do
        selected_specs+=("${catalog_specs[index]}")
    done
fi
catalog_spec_list=$(IFS=,; printf '%s' "${selected_specs[*]}")

verify_profile() {
    case "$1" in
        catalog|catalog-*)
            DINEXT_DMS_BROWSER_FIXTURE="$state/session.json" stage catalog "$modules/.bin/cypress" run \
                --headless --browser electron --project "$repo" --spec "$catalog_spec_list" \
                --config "$ui_config" "${report[@]}"
            ;;
        folders) stage folders bash scripts/run-folder-browser.sh "$bench_dir" "${report[@]}" ;;
        folders-*) DINEXT_DMS_FOLDER_SUITES="${1#folders-}" stage folders \
            bash scripts/run-folder-browser.sh "$bench_dir" "${report[@]}" ;;
        assigned-approvers) stage assigned-approvers bash scripts/run-assigned-approvers-browser.sh "$bench_dir" "${report[@]}" ;;
        release) stage release bash scripts/run-release-browser.sh "$bench_dir" "${report[@]}" ;;
    esac
}

profiles=("$profile")
[[ "$profile" != all ]] || profiles=(catalog folders assigned-approvers release)
status=0
fixture_action=seed
if [[ "$profile" = all || "$profile" = catalog-* ]] &&
   [[ ",$catalog_spec_list," = *,cypress/e2e/revision_checklists.cy.js,* ]]; then
    fixture_action=seed-checklists
fi
stage fixtures run_fixture "$fixture_action" || status=1
for browser_profile in "${profiles[@]}"; do
    if [[ "$browser_profile" != catalog* || "$status" = 0 ]]; then
        verify_profile "$browser_profile" || status=1
    fi
done
exit "$status"
