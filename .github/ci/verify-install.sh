#!/usr/bin/env bash
set -euo pipefail

src=$(cd "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$1"
profile=${2:-all}
case "$profile" in
    all|recovery|server|server-0|server-1) ;;
    *) printf 'Unknown DMS install verification profile: %s\n' "$profile" >&2; exit 2 ;;
esac
site=ci.test
restored=restore.ci.test
results="$RUNNER_TEMP/dms-install-results"
backup="$RUNNER_TEMP/dms-backup"
umask 077
mkdir -p "$results" "$backup"
bench version | tee "$results/versions.txt"
for app in frappe erpnext dinext_common document_management dinext_dms; do
    printf '%s %s\n' "$app" "$(git -C "apps/$app" rev-parse HEAD)"
done > "$results/app-commits.txt"

bench --site "$site" migrate
bench --site "$site" set-config allow_tests True --parse
bench --site "$site" set-config mute_emails True --parse

bench --site "$site" execute dinext_dms.tests.fixtures.seed --kwargs '{"with_workflow": False}'
bench --site "$site" execute frappe.client.set_value --args '["Document Management Settings", "Document Management Settings", "enable_file_encryption", 1]' >/dev/null

run_server_tests() {
    "env/bin/python" -m pip install unittest-xml-reporting==3.2.0
    if [[ "$profile" = server-* ]]; then
        (cd sites && CI=true ../env/bin/python "$src/run_server_group.py" "$site" "${profile#server-}" "$results/server-tests.xml")
    else
        CI=true bench --site "$site" run-tests --app dinext_dms --junit-xml-output "$results/server-tests.xml"
    fi
    python - "$results/server-tests.xml" <<'PY'
import sys
from xml.etree import ElementTree

report = ElementTree.parse(sys.argv[1])
cases = report.findall(".//testcase")
failed = [case.get("name") for case in cases if any(case.find(tag) is not None for tag in ("failure", "error", "skipped"))]
if not cases:
    raise SystemExit("No DMS server tests ran")
if failed:
    raise SystemExit("DMS tests failed or were skipped: " + ", ".join(failed))
print(f"All {len(cases)} DMS server tests passed")
PY
}

if [[ "$profile" = server || "$profile" = server-* ]]; then
    run_server_tests
    exit
fi

revision=$(bench --site "$site" execute dinext_dms.ingestion.ingest --kwargs "{
    'filename': 'recovery.txt',
    'content': b'Dinext DMS recovery fixture',
    'operation_id': 'ci-recovery-ingest',
    'title': 'Recovery fixture',
    'document_number': 'CI-RECOVERY',
    'company': 'DMS Acceptance Company',
    'category': 'DMS Acceptance Archive',
    'management_mode': 'Archive'
}" | jq -er .name)
bench --site "$site" execute dinext_dms.revisions.register_archive --args "['$revision', 'ci-recovery-register']" >/dev/null

env/bin/python "$src/encrypted-recovery.py" verify "$site" "$revision" | tee "$results/source-original.json"
bench --site "$site" execute dinext_dms.tests.recovery_case.prepare > "$results/recovery-case.json"
doc=$(jq -er .document "$results/recovery-case.json")
args=$(jq -nc --arg doc "$doc" '[[$doc]]')
bench --site "$site" execute dinext_dms.integrity.recovery_manifest --args "$args" | jq -S . > "$results/source-history.json"

bench --site "$site" backup --with-files --ignore-backup-conf \
    --backup-path-db "$backup/database.sql.gz" \
    --backup-path-files "$backup/public-files.tar" \
    --backup-path-private-files "$backup/private-files.tar" \
    --backup-path-conf "$backup/site-config.json"
tar -czf "$backup/dinext-dms.tar.gz" -C "sites/$site/private" dinext_dms

bench new-site "$restored" --db-host "${DINEXT_DMS_DB_HOST:-127.0.0.1}" --db-port "${DINEXT_DMS_DB_PORT:-3306}" \
    --db-root-username "${DINEXT_DMS_DB_ROOT_USERNAME:-root}" --mariadb-user-host-login-scope '%' \
    --db-root-password "$DINEXT_DMS_DB_ROOT_PASSWORD" --admin-password "$DINEXT_DMS_ADMIN_PASSWORD"
bench --site "$restored" restore "$backup/database.sql.gz" --db-root-username "${DINEXT_DMS_DB_ROOT_USERNAME:-root}" --db-root-password "$DINEXT_DMS_DB_ROOT_PASSWORD" \
    --with-public-files "$backup/public-files.tar" --with-private-files "$backup/private-files.tar"
tar -xzf "$backup/dinext-dms.tar.gz" -C "sites/$restored/private" --no-same-owner
env/bin/python "$src/encrypted-recovery.py" restore-key "$restored" "$backup/site-config.json"
env/bin/python "$src/encrypted-recovery.py" verify "$restored" "$revision" | tee "$results/restored-original.json"
cmp "$results/source-original.json" "$results/restored-original.json"
bench --site "$restored" execute dinext_dms.integrity.verify_recovery | tee "$results/recovery.json"
jq -e '.sealed_revisions >= 3 and .issues == []' "$results/recovery.json" >/dev/null
bench --site "$restored" execute dinext_dms.integrity.recovery_manifest --args "$args" | jq -S . > "$results/restored-history.json"
cmp "$results/source-history.json" "$results/restored-history.json"
bench --site "$restored" set-config enable_parallel_workflow_approval True --parse
bench --site "$restored" set-config mute_emails True --parse
bench --site "$restored" execute dinext_dms.tests.recovery_case.resume \
    --kwargs "$(jq -c '{case:.}' "$results/recovery-case.json")" | tee "$results/resumed.json"
jq -e '.continued == true' "$results/resumed.json" >/dev/null

if [[ "$profile" = all ]]; then
    run_server_tests
fi
