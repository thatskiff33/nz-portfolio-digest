#!/bin/sh
# Run from Sekreton Deploy & Publish against an already provisioned Compose host.
# The update itself is scripts/server-update.sh, which the server runs whenever this key
# signs in: see "Optional Sekreton deployment action" in docs/DEPLOY.md.
set -eu
umask 077
: "${DEPLOY_HOST:?Set DEPLOY_HOST}"
: "${DEPLOY_USER:?Set DEPLOY_USER}"
: "${DEPLOY_SSH_KEY:?Set DEPLOY_SSH_KEY}"
: "${DEPLOY_KNOWN_HOSTS:?Set DEPLOY_KNOWN_HOSTS}"

# These become an ssh argument. Limit them to unambiguous host/user syntax.
case "$DEPLOY_HOST" in *[!a-zA-Z0-9.-]*|'') exit 2;; esac
case "$DEPLOY_USER" in *[!a-zA-Z0-9_-]*|-*|'') exit 2;; esac

mkdir -p /tmp/scratch
deploy_scratch=$(mktemp -d /tmp/scratch/portfolio-deploy.XXXXXX)
trap 'rm -rf "$deploy_scratch"' EXIT HUP INT TERM
printf '%s\n' "$DEPLOY_SSH_KEY" > "$deploy_scratch/key"
printf '%s\n' "$DEPLOY_KNOWN_HOSTS" > "$deploy_scratch/known_hosts"
# The server ignores this word and runs its forced command. If the key was installed without
# one, the word is not a command there, so the deploy fails instead of getting a shell.
ssh -i "$deploy_scratch/key" -o BatchMode=yes -o IdentitiesOnly=yes \
    -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$deploy_scratch/known_hosts" \
    "$DEPLOY_USER@$DEPLOY_HOST" portfolio-digest-update </dev/null
