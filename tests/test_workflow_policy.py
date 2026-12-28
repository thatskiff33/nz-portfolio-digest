"""GitHub workflows, image pins and code ownership keep their security settings.

SECURITY.md explains why each rule is here. If a rule fails, fix the workflow; do not relax
the rule.
"""

import re
from pathlib import Path

import pytest
import yaml
from conftest import UniqueKeySafeLoader

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
OWNER = "@thatskiff33"
PROTECTED_PATHS = {
    "/.github/",
    "/.sekreton/",
    "/scripts/",
    "/deploy/",
    "/Dockerfile",
    "/.dockerignore",
    "/compose.yaml",
    "AGENTS.md",
    "CLAUDE.md",
    "/SECURITY.md",
    "/docs/WORKING-AGREEMENT.md",
    "/tests/test_workflow_policy.py",
    "/tests/test_hidden_text.py",
    "/tests/test_commit_emails.py",
}
# Files that should not exist, but would weaken a guard or steer an agent if a PR added them.
PROTECTED_IF_ADDED = {
    "AGENTS.override.md",
    "CLAUDE.local.md",
    ".agents/",
    ".claude/",
    ".codex/",
    ".mcp.json",
    "/compose*.y*ml",
    "/docker-compose*.y*ml",
    "/.gitleaks.toml",
    "/.gitleaksignore",
}

PINNED_ACTION = re.compile(r"[\w.-]+/[\w.-]+(?:/[\w./-]+)?@[0-9a-f]{40}")
PINNED_IMAGE = re.compile(r"\S+@sha256:[0-9a-f]{64}")
# These run with the base repo's token and secrets while handling a stranger's PR.
UNSAFE_TRIGGERS = {"pull_request_target", "workflow_run"}
READ_ONLY = {"contents": "read"}
# Job permissions beyond READ_ONLY, by workflow file name.
EXTRA_PERMISSIONS = {"codeql.yml": {"security-events": "write"}}


def load(text):
    return yaml.load(text, Loader=UniqueKeySafeLoader)  # noqa: S506 - SafeLoader subclass


def workflow_problems(name, workflow):
    problems = []
    # PyYAML reads the bare key `on` as the boolean True.
    triggers = workflow[True]
    triggers = {triggers} if isinstance(triggers, str) else set(triggers)
    problems += [f"unsafe trigger {trigger}" for trigger in sorted(triggers & UNSAFE_TRIGGERS)]
    if workflow.get("permissions") != READ_ONLY:
        problems.append("top-level permissions are not exactly contents: read")

    allowed = READ_ONLY | EXTRA_PERMISSIONS.get(name, {})
    for job_name, job in workflow["jobs"].items():
        permissions = job.get("permissions", {})
        if not isinstance(permissions, dict) or not permissions.items() <= allowed.items():
            problems.append(f"{job_name}: extra permissions")
        if "timeout-minutes" not in job:
            problems.append(f"{job_name}: no timeout-minutes")
        # A job can call a reusable workflow with `uses`, just as a step calls an action.
        for step in [job, *job.get("steps", [])]:
            uses = step.get("uses")
            if uses is not None and not PINNED_ACTION.fullmatch(uses):
                problems.append(f"{job_name}: {uses} is not pinned to a commit")
            if (
                uses is not None
                and uses.lower().startswith("actions/checkout@")
                and step.get("with", {}).get("persist-credentials") is not False
            ):
                problems.append(f"{job_name}: checkout keeps its credentials")
            # It may hold text a PR author controls. Use `env:` instead, as pr-text.yml does.
            if "${{" in step.get("run", ""):
                problems.append(f"{job_name}: expression interpolated into a script")
    return problems


def workflow_images(workflow):
    for job in workflow["jobs"].values():
        for container in [job.get("container"), *job.get("services", {}).values()]:
            if container is not None:
                yield container if isinstance(container, str) else container["image"]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_workflow_is_locked_down(path):
    assert workflow_problems(path.name, load(path.read_text())) == []


SAFE_WORKFLOW = f"""\
on: pull_request
permissions:
  contents: read
jobs:
  check:
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@{"a" * 40}
        with:
          persist-credentials: false
      - run: echo "$TITLE"
"""


@pytest.mark.parametrize(
    "safe,weakened,problem",
    [
        ("on: pull_request", "on: pull_request_target", "unsafe trigger"),
        ("on: pull_request", "on: [push, workflow_run]", "unsafe trigger"),
        ("on: pull_request", "on:\n  pull_request_target:\n    types: [opened]", "unsafe trigger"),
        ("permissions:\n  contents: read\n", "", "top-level permissions"),
        ("permissions:\n  contents: read", "permissions: write-all", "top-level permissions"),
        ("    steps:", "    permissions: write-all\n    steps:", "extra permissions"),
        (
            "    steps:",
            "    permissions:\n      security-events: write\n    steps:",
            "extra permissions",
        ),
        ("    timeout-minutes: 5\n", "", "no timeout-minutes"),
        ("a" * 40, "v7", "not pinned"),
        ("a" * 40, "a" * 7, "not pinned"),
        (f"actions/checkout@{'a' * 40}", "./.github/actions/local", "not pinned"),
        (
            "    steps:",
            "    uses: owner/repo/.github/workflows/x.yml@v1\n    steps:",
            "not pinned",
        ),
        ("persist-credentials: false", "persist-credentials: true", "keeps its credentials"),
        ("        with:\n          persist-credentials: false\n", "", "keeps its credentials"),
        ("$TITLE", "${{ github.event.pull_request.title }}", "interpolated"),
        ("$TITLE", "${{github.head_ref}}", "interpolated"),
        ("$TITLE", "${{ format('{0}', GitHub.Event['number']) }}", "interpolated"),
    ],
)
def test_weakened_workflow_is_reported(safe, weakened, problem):
    assert workflow_problems("ci.yml", load(SAFE_WORKFLOW)) == []
    assert safe in SAFE_WORKFLOW
    problems = workflow_problems("ci.yml", load(SAFE_WORKFLOW.replace(safe, weakened, 1)))
    assert len(problems) == 1 and problem in problems[0], problems


def test_container_images_are_pinned_by_digest():
    images = [image for path in WORKFLOWS for image in workflow_images(load(path.read_text()))]
    services = load((ROOT / "compose.yaml").read_text())["services"].values()
    images += [service["image"] for service in services if "image" in service]
    dockerfile = (ROOT / "Dockerfile").read_text()
    images += re.findall(r"^FROM\s+(?:--\S+\s+)*(\S+)", dockerfile, re.M | re.I)
    images += re.findall(r"--from=(\S+)", dockerfile)
    assert images
    assert [image for image in images if not PINNED_IMAGE.fullmatch(image)] == []


def test_dependabot_waits_a_week_after_a_release():
    updates = load((ROOT / ".github" / "dependabot.yml").read_text())["updates"]
    assert updates
    assert [
        entry["package-ecosystem"]
        for entry in updates
        if entry.get("cooldown", {}).get("default-days", 0) < 7
    ] == []


def test_protected_paths_need_the_owner():
    lines = (ROOT / ".github" / "CODEOWNERS").read_text().splitlines()
    rules = [line.split() for line in lines if line.strip() and not line.startswith("#")]
    # The last matching rule wins on GitHub, so one rule without the owner could undo another.
    assert [rule for rule in rules if rule[1:] != [OWNER]] == []
    assert {rule[0] for rule in rules} >= PROTECTED_PATHS | PROTECTED_IF_ADDED
    assert [path for path in PROTECTED_PATHS if not (ROOT / path.lstrip("/")).exists()] == []
