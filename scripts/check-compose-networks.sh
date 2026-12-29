#!/bin/sh
# Checks which containers can reach the internet, against docs/DEPLOY.md, "Container
# networks". Run it on the server after an update; it restarts nothing. CI runs it too.
# `db` must be running. It prints one line per check and exits non-zero if any fails.
set -eu
cd "$(dirname "$0")/.."

# A well-known public resolver. Only a TCP connection is opened, and nothing is sent.
PUBLIC_HOST=1.1.1.1
PUBLIC_PORT=443

# BusyBox nc, as shipped in postgres:18-alpine. Not wget, which also fails when it connects
# but dislikes the answer, and so would report an open network as blocked.
db_connects() {
    docker compose exec -T db sh -c \
        'if nc -z -w 5 "$1" "$2" 2>/dev/null; then echo open; else echo blocked; fi' \
        sh "$1" "$2" </dev/null || true
}

CONNECT='
import socket, sys
try:
    socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=5).close()
    print("open")
except OSError:
    print("blocked")
'
# From a throwaway container of the service named first.
run_connects() {
    docker compose run --rm -T --no-deps --entrypoint python "$1" \
        -c "$CONNECT" "$2" "$3" </dev/null || true
}

# The dashboard is optional. Without a running one, check a throwaway container instead.
web_container=$(docker compose ps --quiet web)
if [ -z "$web_container" ]; then
    # Updates skip this image when the dashboard is off. Built by `run` instead, its build
    # log would be mixed into the answer.
    docker compose build web >&2
fi
web_connects() {
    if [ -n "$web_container" ]; then
        docker compose exec -T web python -c "$CONNECT" "$1" "$2" </dev/null || true
    else
        run_connects web "$1" "$2"
    fi
}

failed=0
# A check that could not run gives neither answer, so it never passes as "blocked".
expect() {
    if [ "$3" = "$2" ]; then
        echo "ok: $1 is $2"
    else
        echo "FAILED: $1 should be $2, but is ${3:-unknown (the check did not run)}"
        failed=1
    fi
}

# The first and third lines show that the test itself works, so that "blocked" means blocked.
expect "db to its own port" open "$(db_connects 127.0.0.1 5432)"
expect "db to the internet" blocked "$(db_connects "$PUBLIC_HOST" "$PUBLIC_PORT")"
expect "migrate to the internet" open "$(run_connects migrate "$PUBLIC_HOST" "$PUBLIC_PORT")"
expect "web to the database" open "$(web_connects db 5432)"
expect "web to the internet" blocked "$(web_connects "$PUBLIC_HOST" "$PUBLIC_PORT")"
exit "$failed"
