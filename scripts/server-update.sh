#!/bin/sh
# Updates this server to the latest `main`: backs up, pulls, builds, migrates, restarts.
# The deploy key can run this and nothing else, so it takes no arguments and must never read
# SSH_ORIGINAL_COMMAND, which whoever holds the key controls. See "Optional Sekreton
# deployment action" in docs/DEPLOY.md.
set -eu
# Whoever holds the key controls this input too, so nothing below may read an answer from it.
exec </dev/null
cd "$(dirname "$0")/.."
# One update at a time. The lock is released once this script, and anything it started, ends.
# Commands typed by hand do not take it, so updates by hand should run this script too.
exec 9<.
if ! flock -n 9; then
    echo "server-update: another update is already running" >&2
    exit 1
fi
test "$(git branch --show-current)" = main
git diff --quiet -- . ":!schedules.toml"
git diff --cached --quiet
previous_release=$(git rev-parse HEAD)
previous_revision=$(docker compose exec -T db psql -U portfolio -d portfolio -Atc \
    'SELECT version_num FROM alembic_version')
backup_result=$(docker compose run --rm backup --once)
printf '%s\n' "$backup_result"
# Record recovery metadata before changing the release. Keep this beside the dump.
# BACKUP_DIR is normally configured in .env; use Compose's mounted backup directory
# for metadata too, without sourcing .env or printing its values.
# Expand the metadata filename inside the backup container.
# shellcheck disable=SC2016
docker compose run --rm --entrypoint sh backup -c '
    umask 077
    cat > "/backups/pre-update-$(date -u +%Y%m%dT%H%M%SZ).txt"
' <<EOF
$previous_release
$previous_revision
$backup_result
EOF
# The private server schedule is backed up and restored around the fast-forward update.
schedule_backup=$(mktemp)
cp schedules.toml "$schedule_backup"
trap 'cp "$schedule_backup" schedules.toml; chmod 0644 schedules.toml; rm -f "$schedule_backup"' EXIT HUP INT TERM
git restore schedules.toml
# Git replaces this file rather than writing into it, so this run finishes on the old copy.
git pull --ff-only origin main
cp "$schedule_backup" schedules.toml
# The scheduler runs as uid 10001 and must be able to read the bind-mounted file.
chmod 0644 schedules.toml
rm -f "$schedule_backup"
trap - EXIT HUP INT TERM
# Compose includes stopped containers with --all. Never execute the private .env.
web_enabled=false
web_container=$(docker compose ps --all --quiet web)
if [ -n "$web_container" ]; then
    web_enabled=true
elif [ -f .env ] && awk '
    /^[[:space:]]*(export[[:space:]]+)?DASHBOARD_PASSWORD[[:space:]]*=/ {
        value = $0
        sub(/^[^=]*=[[:space:]]*/, "", value)
        sub(/[[:space:]]+$/, "", value)
        quote = substr(value, 1, 1)
        if (quote == "\042" || quote == "\047") {
            value = substr(value, 2)
            end = index(value, quote)
            if (end) value = substr(value, 1, end - 1)
        } else {
            sub(/[[:space:]]+#.*/, "", value)
            if (value ~ /^#/) value = ""
        }
        enabled = length(value) > 0
    }
    END { exit !enabled }
' .env; then
    web_enabled=true
fi
set -- migrate scheduler
if [ "$web_enabled" = true ]; then set -- "$@" web; fi
docker compose build "$@"
docker compose stop scheduler web
# Retire the standalone year-end timer used before November 2026.
if command -v systemctl >/dev/null 2>&1 &&
    systemctl --user list-unit-files portfolio-digest-year-end.timer --no-legend |
        grep -q '^portfolio-digest-year-end.timer'; then
    systemctl --user disable --now portfolio-digest-year-end.timer
    rm -f "$HOME/.config/systemd/user/portfolio-digest-year-end.service" \
        "$HOME/.config/systemd/user/portfolio-digest-year-end.timer"
    systemctl --user daemon-reload
fi
# Apply any change to the database container first. `migrate` cannot reach a database that is
# still on the previous release's network.
docker compose up -d --no-deps --wait db
docker compose run --rm migrate
docker compose run --rm migrate health
set -- db backup scheduler
if [ "$web_enabled" = true ]; then set -- "$@" web; fi
docker compose up -d --no-deps "$@"
