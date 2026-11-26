#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 || ! $2 =~ ^[A-Za-z0-9][A-Za-z0-9.-]*$ ]]; then
    echo "Usage: bash scripts/install.sh BENCH_DIRECTORY SITE_NAME" >&2
    exit 2
fi

source_root=$(cd "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
bench_dir=$(realpath -m -- "$1")
site=$2
if [[ -e "$bench_dir" ]]; then
    echo "Choose a new bench directory: $bench_dir" >&2
    exit 2
fi

if [[ -n "$(git -C "$source_root" status --porcelain --untracked-files=no)" ]]; then
    echo "Install from a clean Git checkout." >&2
    exit 2
fi

dms_sha=$(git -C "$source_root" rev-parse HEAD)
python=${DINEXT_DMS_PYTHON:-python3.12}
db_host=${DINEXT_DMS_DB_HOST:-127.0.0.1}
db_port=${DINEXT_DMS_DB_PORT:-3306}
db_root_user=${DINEXT_DMS_DB_ROOT_USERNAME:-root}
redis_url=${DINEXT_DMS_REDIS_URL:-redis://127.0.0.1:6379}

stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT

fetch_at_commit() {
    local app=$1 url=$2 sha=$3
    if [[ ! "$sha" =~ ^[0-9a-f]{40}$ ]]; then
        echo "Expected a full Git commit for $app, got $sha" >&2
        exit 1
    fi
    git init --quiet "$stage/$app"
    git -C "$stage/$app" fetch --quiet --no-tags --depth=1 "$url" "$sha"
    git -C "$stage/$app" checkout --quiet -b pinned FETCH_HEAD
    if [[ "$(git -C "$stage/$app" rev-parse HEAD)" != "$sha" ]]; then
        echo "Fetched the wrong commit for $app" >&2
        exit 1
    fi
}

declare -A sources commits
while read -r app url sha; do
    [[ -n "$app" && "$app" != \#* ]] || continue
    sources[$app]=$url
    commits[$app]=$sha
    fetch_at_commit "$app" "$url" "$sha"
done < "${DINEXT_DMS_APPS_LOCK:-$source_root/apps.lock}"

sources[dinext_dms]=https://github.com/Dinext-pro/dinext-dms.git
commits[dinext_dms]=$dms_sha
fetch_at_commit dinext_dms "$source_root" "$dms_sha"

bench init "$bench_dir" --python "$python" --frappe-path "file://$stage/frappe" \
    --frappe-branch pinned --skip-assets --skip-redis-config-generation --no-procfile --no-backups

cd "$bench_dir"
# Configure the bench before Frappe imports hooks and connects to Redis.
python3 - "$redis_url" "$db_host" "$db_port" <<'CONFIG'
import subprocess, sys

redis, host, port = sys.argv[1:]
settings = {
    "redis_cache": redis, "redis_queue": redis, "redis_socketio": redis,
    "db_host": host, "db_port": int(port), "server_script_enabled": True,
}
args = ["bench", "config", "set-common-config"]
for key, value in settings.items():
    args.extend(["-c", key, repr(value)])
subprocess.run(args, check=True)
CONFIG

apps=(erpnext dinext_common document_management dinext_dms)
for app in "${apps[@]}"; do
    bench get-app --branch pinned --skip-assets "$app" "file://$stage/$app"
done

for app in frappe "${apps[@]}"; do
    actual=$(git -C "apps/$app" rev-parse HEAD)
    if [[ "$actual" != "${commits[$app]}" ]]; then
        echo "Bench installed the wrong commit for $app" >&2
        exit 1
    fi
    # Keep a usable remote when the temporary repositories are removed.
    origin=$(git -C "apps/$app" remote)
    git -C "apps/$app" remote set-url "$origin" "${sources[$app]}"
    git -C "apps/$app" checkout --quiet --detach "$actual"
    printf '%s %s\n' "$app" "$actual"
done

site_options=(
    --db-host "$db_host" --db-port "$db_port" --db-root-username "$db_root_user"
    --mariadb-user-host-login-scope '%'
)
if [[ -n "${DINEXT_DMS_DB_ROOT_PASSWORD:-}" ]]; then
    site_options+=(--db-root-password "$DINEXT_DMS_DB_ROOT_PASSWORD")
fi
if [[ -n "${DINEXT_DMS_ADMIN_PASSWORD:-}" ]]; then
    site_options+=(--admin-password "$DINEXT_DMS_ADMIN_PASSWORD")
fi

bench new-site "$site" "${site_options[@]}" --set-default
bench --site "$site" set-config enable_parallel_workflow_approval True --parse
for app in "${apps[@]}"; do
    bench --site "$site" install-app "$app"
done
bench --site "$site" migrate
bench build
bench --site "$site" list-apps
