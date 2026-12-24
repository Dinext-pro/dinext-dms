#!/usr/bin/env bash
set -euo pipefail
umask 077

source_root=$(cd -- "$(dirname -- "$0")/../.." && pwd -P)
results="$RUNNER_TEMP/dms-install-results"
profile=$2
cd "$1"
for app in frappe erpnext dinext_common document_management dinext_dms; do
    printf '%s %s\n' "$app" "$(git -C "apps/$app" rev-parse HEAD)"
done > "$results/app-commits.txt"

bench --site ci.test set-config host_name http://localhost:8000
bench --site ci.test set-config allow_tests True --parse
bench --site ci.test set-config mute_emails True --parse
bench --site ci.test execute dinext_dms.tests.fixtures.seed --kwargs '{"with_workflow": False}'
bench --site ci.test execute frappe.client.set_value \
    --args '["Document Management Settings", "Document Management Settings", "enable_file_encryption", 1]'
bench --site ci.test serve --port 8000 --noreload > "$results/web.log" 2>&1 &
web=$!
bench worker --queue short,default,long > "$results/worker.log" 2>&1 &
worker=$!
trap 'kill "$web" "$worker" 2>/dev/null || true' EXIT
curl --retry 30 --retry-connrefused --retry-delay 2 -fsS http://localhost:8000/api/method/ping
if [[ "$profile" = release ]]; then
    bench --site ci.test execute dinext_dms.tests.concurrent_use_cases.run > "$results/concurrent.json" 2> "$results/concurrent.log"
    bench --site ci.test execute dinext_dms.tests.test_release_concurrency.run > "$results/activation-race.json" 2> "$results/activation-race.log"
fi
bash "$source_root/.github/ci/verify-browser.sh" "$PWD" "$results" "$profile"
