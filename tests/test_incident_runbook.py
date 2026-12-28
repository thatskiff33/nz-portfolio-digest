"""The rotation runbook covers every secret the server is given, and what then holds it."""

import re
from pathlib import Path

import yaml
from conftest import UniqueKeySafeLoader

ROOT = Path(__file__).resolve().parents[1]
SECRET = re.compile(r"PASSWORD|TOKEN|SECRET|KEY|PUSH_URL|NTFY_URL|PUSHOVER_USER|CLIENT_ID")
# Held in Sekreton's settings, but they open or identify the server.
DEPLOY_SECRETS = {"DEPLOY_SSH_KEY", "DEPLOY_KNOWN_HOSTS"}


def services_holding_each_secret():
    compose = yaml.load(
        (ROOT / "compose.yaml").read_text(),
        Loader=UniqueKeySafeLoader,  # noqa: S506 - SafeLoader subclass
    )
    holders = {name: set() for name in DEPLOY_SECRETS}
    for service, settings in compose["services"].items():
        for name in re.findall(r"\$\{([A-Z0-9_]+)", str(settings)):
            if SECRET.search(name):
                holders.setdefault(name, set())
                # `migrate` is started afresh for every command, so it never needs recreating.
                if service != "migrate":
                    holders[name].add(service)
    return holders


def test_rotation_table_names_every_secret_and_the_services_to_recreate():
    # A service left out here would keep running with the leaked secret.
    documented = {}
    for line in (ROOT / "docs/INCIDENT.md").read_text().splitlines():
        if line.startswith("|"):
            cells = line.strip("|").split("|")
            for name in re.findall(r"`([A-Z0-9_]+)`", cells[0]):
                documented[name] = set(re.findall(r"`([a-z]+)`", cells[-1]))
    expected = services_holding_each_secret()
    assert "APP_DB_PASSWORD" in expected
    assert {name: documented.get(name) for name in expected} == expected
