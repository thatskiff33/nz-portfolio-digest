"""The rotation runbook covers every secret the server is given, and what then holds it."""

import re
from pathlib import Path

from conftest import load_compose

ROOT = Path(__file__).resolve().parents[1]
SECRET = re.compile(r"PASSWORD|TOKEN|SECRET|KEY|PUSH_URL|NTFY_URL|PUSHOVER_USER|CLIENT_ID")
# Held in Sekreton's settings, but they open or identify the server.
DEPLOY_SECRETS = {"DEPLOY_SSH_KEY", "DEPLOY_KNOWN_HOSTS"}


def services_holding_each_secret():
    holders = {name: set() for name in DEPLOY_SECRETS}
    for service, settings in load_compose()["services"].items():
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


def test_evidence_is_saved_before_the_files_it_covers_are_changed():
    runbook = (ROOT / "docs/INCIDENT.md").read_text()
    save = runbook.split("\n## 2. ")[1].split("\n## 3. ")[0]
    for source in (
        '-name "authorized_keys*"',
        "/etc/ssh ",
        "/etc/crontab",
        "/etc/cron.*",
        "/var/spool/cron",
        "/etc/systemd",
        "/home/*/.config/systemd",
        "systemctl --user list-timers",
        "sudo systemctl list-timers",
    ):
        assert source in save, source
    # The server's private keys must not end up in the folder that gets copied around.
    assert '--exclude="*ssh_host_*_key*"' in save


def test_owner_cannot_be_locked_out_by_following_the_steps():
    runbook = (ROOT / "docs/INCIDENT.md").read_text()
    cut_off = runbook.split("\n## 1. ")[1].split("\n## 2. ")[0]
    assert cut_off.index("keyboard and screen") < cut_off.index("Unplug its network cable")
    own_key = runbook.split("\n### Changing your own SSH key\n")[1].split("\n### ")[0]
    order = [own_key.index(text) for text in ("ssh-keygen", ".pub`", "ssh -F", "delete the old")]
    assert order == sorted(order)
    # Otherwise the computer's own SSH settings can offer the old key, and the test proves nothing.
    assert "ssh -F none -o IdentitiesOnly=yes" in own_key
    # Where SSH answers only over Tailscale, the old lines can only go once it is back.
    rejoin = runbook.split("tailscale up")[1].split("\n3. ")[0]
    assert "delete any old lines" in rejoin
