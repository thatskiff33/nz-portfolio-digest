"""The rotation runbook covers every secret the server is given."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRET = re.compile(r"PASSWORD|TOKEN|SECRET|KEY|PUSH_URL|NTFY_URL|PUSHOVER_USER|CLIENT_ID")
# Held in Sekreton's settings, but they open or identify the server.
DEPLOY_SECRETS = {"DEPLOY_SSH_KEY", "DEPLOY_KNOWN_HOSTS"}


def test_every_server_secret_is_in_the_rotation_table():
    variables = set(re.findall(r"\$\{([A-Z0-9_]+)", (ROOT / "compose.yaml").read_text()))
    secrets = {name for name in variables if SECRET.search(name)} | DEPLOY_SECRETS
    assert "APP_DB_PASSWORD" in secrets
    runbook = (ROOT / "docs/INCIDENT.md").read_text()
    rows = "\n".join(line for line in runbook.splitlines() if line.startswith("|"))
    assert sorted(name for name in secrets if f"`{name}`" not in rows) == []
