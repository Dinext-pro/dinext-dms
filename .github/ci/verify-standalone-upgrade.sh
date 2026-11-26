#!/usr/bin/env bash
set -euo pipefail

src=$(cd "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$1"
site=upgrade.ci.test
old_sha=222153573e03207ad4ae23414d71148c000c8f1c
source_url=$(git -C apps/document_management remote get-url "$(git -C apps/document_management remote | head -1)")
old_source="$RUNNER_TEMP/dms-standalone-upgrade/document_management"
mkdir -p "$old_source"
git init --quiet "$old_source"
git -C "$old_source" fetch --quiet --depth=1 --no-tags "$source_url" "$old_sha"
git -C "$old_source" checkout --quiet --detach FETCH_HEAD
test "$(git -C "$old_source" rev-parse HEAD)" = "$old_sha"

bench new-site "$site" --db-host "${DINEXT_DMS_DB_HOST:-127.0.0.1}" --db-port "${DINEXT_DMS_DB_PORT:-3306}" \
    --db-root-username "${DINEXT_DMS_DB_ROOT_USERNAME:-root}" --db-root-password "$DINEXT_DMS_DB_ROOT_PASSWORD" \
    --mariadb-user-host-login-scope '%' --admin-password "$DINEXT_DMS_ADMIN_PASSWORD"
bench --site "$site" set-config mute_emails True --parse
PYTHONPATH="$old_source${PYTHONPATH:+:$PYTHONPATH}" bench --site "$site" install-app document_management
state="$RUNNER_TEMP/dms-standalone-upgrade/fixture.json"
PYTHONPATH="$old_source${PYTHONPATH:+:$PYTHONPATH}" env/bin/python "$src/standalone-upgrade.py" seed "$site" "$state" "$old_source"
bench --site "$site" migrate
env/bin/python "$src/standalone-upgrade.py" verify "$site" "$state" "$(realpath apps/document_management)"
