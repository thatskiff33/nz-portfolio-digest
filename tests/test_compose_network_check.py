"""The network check only passes when every container's access was really tested."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check-compose-networks.sh"
pytestmark = [
    pytest.mark.posix,
    pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="needs POSIX"),
]

# What a container prints for each check on a correctly set up server.
HEALTHY = {
    "DB_SELF": "open",
    "DB_INTERNET": "blocked",
    "MIGRATE_INTERNET": "open",
    "WEB_DB": "open",
    "WEB_INTERNET": "blocked",
}
# An empty answer stands for a container that is not running.
DOCKER = """#!/bin/sh
printf '%s\\n' "$*" >> "$LOG"
# As Compose does, `run` prints the build log first when the image has not been built.
case "$*" in
  'compose build web') touch "$LOG.built" ;;
  *' --entrypoint python web '*) [ -e "$LOG.built" ] || echo '#1 building' ;;
esac
answer() { if [ -n "$1" ]; then echo "$1"; else exit 1; fi; }
case "$*" in
  'compose build web') echo '#1 building' ;;
  'compose ps --quiet web') printf '%s' "$WEB_CONTAINER" ;;
  *' db sh -c '*' 127.0.0.1 5432') answer "$DB_SELF" ;;
  *' db sh -c '*) answer "$DB_INTERNET" ;;
  *' python migrate '*) answer "$MIGRATE_INTERNET" ;;
  *' web '*' db 5432') answer "$WEB_DB" ;;
  *' web '*) answer "$WEB_INTERNET" ;;
  *) exit 1 ;;
esac
"""


def check(tmp_path, web_container="running-web", **answers):
    docker = tmp_path / "docker"
    docker.write_text(DOCKER)
    docker.chmod(0o755)
    log = tmp_path / "log"
    result = subprocess.run(  # noqa: S603
        [str(SCRIPT)],
        text=True,
        capture_output=True,
        timeout=20,
        env={
            **os.environ,
            **HEALTHY,
            **answers,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "LOG": str(log),
            "WEB_CONTAINER": web_container,
        },
    )
    return result, log.read_text()


@pytest.mark.parametrize("web_container", ["running-web", ""])
def test_passes_on_a_healthy_server_with_or_without_the_dashboard(tmp_path, web_container):
    result, log = check(tmp_path, web_container)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("ok: ") == len(HEALTHY)
    # A running dashboard is tested itself: it may still be on an older release's network.
    assert ("compose exec -T web" in log) == bool(web_container)
    assert ("--entrypoint python web" in log) != bool(web_container)


@pytest.mark.parametrize("name", HEALTHY)
@pytest.mark.parametrize("ran", [True, False])
def test_fails_when_one_check_is_wrong_or_did_not_run(tmp_path, name, ran):
    opposite = {"open": "blocked", "blocked": "open"}[HEALTHY[name]]
    result, _ = check(tmp_path, **{name: opposite if ran else ""})
    assert result.returncode == 1
    assert result.stdout.count("FAILED: ") == 1
    assert result.stdout.count("ok: ") == len(HEALTHY) - 1
