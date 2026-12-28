"""Containers get the documented settings, and only the network access they need."""

import re
from pathlib import Path

import pytest
import yaml
from conftest import UniqueKeySafeLoader

from portfolio_digest.alerts import PushSettings
from portfolio_digest.config import GmailSettings, Settings
from portfolio_digest.mailers import MailSettings

ROOT = Path(__file__).resolve().parents[1]


def load_compose():
    return yaml.load(
        (ROOT / "compose.yaml").read_text(),
        Loader=UniqueKeySafeLoader,  # noqa: S506 - SafeLoader subclass
    )


@pytest.mark.parametrize(
    "document",
    [
        "services: {}\nservices: {}\n",
        "services:\n  migrate:\n    environment:\n      GMAIL_CLIENT_ID: first\n"
        "      GMAIL_CLIENT_ID: second\n",
    ],
)
def test_compose_loader_rejects_duplicate_mapping_keys(document):
    with pytest.raises(yaml.constructor.ConstructorError, match="found duplicate key"):
        yaml.load(document, Loader=UniqueKeySafeLoader)  # noqa: S506 - SafeLoader subclass


@pytest.mark.parametrize("service", ["migrate", "scheduler"])
def test_compose_passes_documented_app_settings(service):
    compose = load_compose()
    documented = set(
        re.findall(r"^\s*(?:#\s*)?([A-Z][A-Z0-9_]*)=", (ROOT / ".env.example").read_text(), re.M)
    )
    expected = {
        (model.model_config.get("env_prefix", "") + name).upper()
        for model in (Settings, GmailSettings, MailSettings, PushSettings)
        for name in model.model_fields
    } & documented
    environment = compose["services"][service]["environment"]
    assert expected <= environment.keys(), sorted(expected - environment.keys())
    for field in GmailSettings.model_fields:
        name = f"GMAIL_{field.upper()}"
        assert environment[name] == "${" + name + ":-}"


def test_networks_limit_outbound_access():
    masquerade = "com.docker.network.bridge.enable_ip_masquerade"
    assert load_compose()["networks"] == {
        "data": {"internal": True},
        "egress": {},
        "dashboard": {"driver_opts": {masquerade: "false"}},
    }


def test_each_service_joins_only_the_networks_it_needs():
    # A service that lists no networks joins the default one, which reaches the internet. A
    # new service has to be added here, so its access is a decision and not an accident.
    services = load_compose()["services"]
    assert {
        name: set(service.get("networks", ["default"])) for name, service in services.items()
    } == {
        "db": {"data"},
        "migrate": {"data", "egress"},
        "scheduler": {"data", "egress"},
        "backup": {"data", "egress"},
        "web": {"data", "dashboard"},
    }
    # `network_mode: host` would bypass all of the above.
    assert [name for name, service in services.items() if "network_mode" in service] == []


def test_only_the_dashboard_publishes_a_port():
    services = load_compose()["services"]
    assert [name for name, service in services.items() if "ports" in service] == ["web"]
