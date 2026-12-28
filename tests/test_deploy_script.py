"""Exercise both halves of a deployment with stand-in SSH, Git and Compose commands."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SH = shutil.which("sh")
pytestmark = [
    pytest.mark.posix,
    pytest.mark.skipif(os.name == "nt" or SH is None, reason="needs POSIX"),
]


@pytest.fixture
def deployment(tmp_path):
    if shutil.which("flock") is None:
        pytest.skip("the server script needs flock")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {
        "git": """
printf 'git %s\n' "$*" >> "$LOG"
case "$*" in
  'branch --show-current') echo main ;;
  'rev-parse HEAD') echo invented-release ;;
  'restore schedules.toml') rm schedules.toml; echo public > schedules.toml ;;
  'pull --ff-only origin main') if [ "$FAIL" = git-pull ]; then exit 1; fi ;;
esac
""",
        "docker": """
printf '%s\n' "$*" >> "$LOG"
case "$*" in
  'compose up '*) cat >> "$LOG.answers" ;;
  'compose ps --all --quiet web') printf '%s' "$WEB_CONTAINER" ;;
  'compose exec -T db psql '*) echo invented-revision ;;
  'compose run --rm --entrypoint sh backup -c '*) cat > "$METADATA" ;;
esac
if [ -n "$FAIL" ]; then
  case "$*" in *"$FAIL"*) exit 1 ;; esac
fi
""",
        "systemctl": "exit 0\n",
    }.items():
        path = bin_dir / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
    schedule = tmp_path / "schedules.toml"
    schedule.write_text("private schedule")
    # As on the server, whatever umask the tests run under.
    schedule.chmod(0o644)
    return tmp_path, bin_dir


def deploy(deployment, password=None, container="", fail=""):
    root, bin_dir = deployment
    if password is not None:
        (root / ".env").write_text(password)
    script = root / "scripts/server-update.sh"
    script.parent.mkdir()
    shutil.copy(SCRIPTS / "server-update.sh", script)
    # As sshd's forced command would: by absolute path, from somewhere else.
    elsewhere = root / "home"
    elsewhere.mkdir()
    result = subprocess.run(  # noqa: S603
        [str(script)],
        # Compose can ask whether to recreate a volume, and would accept a piped answer.
        input="y\n",
        text=True,
        capture_output=True,
        cwd=elsewhere,
        umask=0o077,
        timeout=20,
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "LOG": str(root / "log"),
            "METADATA": str(root / "metadata"),
            "WEB_CONTAINER": container,
            "FAIL": fail,
            "SSH_ORIGINAL_COMMAND": "touch executed",
        },
    )
    assert not list(root.rglob("executed"))
    answers = root / "log.answers"
    assert not answers.exists() or answers.read_text() == ""
    assert "invented-secret" not in result.stdout + result.stderr
    assert (root / "schedules.toml").read_text() == "private schedule"
    if os.name != "nt":
        assert (root / "schedules.toml").stat().st_mode & 0o777 == 0o644
    log = root / "log"
    return result, log.read_text().splitlines() if log.exists() else []


@pytest.mark.parametrize("container", ["running-web", "stopped-web"])
def test_existing_dashboard_is_rebuilt_and_restarted(deployment, container):
    result, log = deploy(deployment, container=container)
    assert result.returncode == 0, result.stderr
    commands = [
        "compose run --rm backup --once",
        "git pull --ff-only origin main",
        "compose build migrate scheduler web",
        "compose stop scheduler web",
        # A change to the database's networks must land before `migrate` tries to reach it.
        "compose up -d --no-deps --wait db",
        "compose run --rm migrate",
        "compose run --rm migrate health",
        "compose up -d --no-deps db backup scheduler web",
    ]
    positions = [log.index(command) for command in commands]
    assert positions == sorted(positions)
    metadata = (deployment[0] / "metadata").read_text()
    assert "invented-release" in metadata and "invented-revision" in metadata


@pytest.mark.parametrize(
    "password,enabled",
    [
        (None, False),
        ("", False),
        ("DASHBOARD_PASSWORD=\n", False),
        ('DASHBOARD_PASSWORD=""\n', False),
        ("DASHBOARD_PASSWORD=''\n", False),
        ("DASHBOARD_PASSWORD= # absent\n", False),
        ('DASHBOARD_PASSWORD="" # absent\n', False),
        ("DASHBOARD_PASSWORD=invented-secret\n", True),
        (' export DASHBOARD_PASSWORD = "invented-secret" # private\n', True),
        ("DASHBOARD_PASSWORD='invented-secret'\n", True),
        ("DASHBOARD_PASSWORD=invented-secret\nDASHBOARD_PASSWORD=\n", False),
        ("DASHBOARD_PASSWORD=$(touch executed)\n", True),
    ],
)
def test_password_detection_is_private_and_does_not_execute_env(deployment, password, enabled):
    result, log = deploy(deployment, password=password)
    assert result.returncode == 0, result.stderr
    suffix = " web" if enabled else ""
    assert f"compose build migrate scheduler{suffix}" in log
    assert f"compose up -d --no-deps db backup scheduler{suffix}" in log


@pytest.mark.parametrize(
    "failure",
    [
        "git-pull",
        "backup --once",
        "compose build",
        "compose up -d --no-deps --wait db",
        "compose run --rm migrate",
        "compose run --rm migrate health",
    ],
)
def test_failed_deploy_never_restarts_services(deployment, failure):
    result, log = deploy(deployment, container="stopped-web", fail=failure)
    assert result.returncode != 0
    started = {
        service
        for command in log
        if command.startswith("compose up")
        for service in ("scheduler", "web", "backup")
        if service in command.split()
    }
    assert started == set()
    if failure.startswith("compose up"):
        assert "compose run --rm migrate" not in log
    if failure in {"compose run --rm migrate", "compose run --rm migrate health"}:
        assert "compose stop scheduler web" in log


def test_second_update_does_nothing_while_one_is_running(deployment):
    import fcntl

    checkout = os.open(deployment[0], os.O_RDONLY)
    try:
        fcntl.flock(checkout, fcntl.LOCK_EX)
        result, log = deploy(deployment)
    finally:
        os.close(checkout)
    assert result.returncode != 0
    assert "already running" in result.stderr
    assert log == []


def run_deploy_script(tmp_path, **overrides):
    """Run deploy.sh with a stand-in ssh. Returns its result and ssh's arguments and input."""
    ssh = tmp_path / "ssh"
    ssh.write_text('#!/bin/sh\nprintf \'%s\\n\' "$@" > "$LOG"\ncat > "$LOG.stdin"\n')
    ssh.chmod(0o755)
    log = tmp_path / "log"
    result = subprocess.run(  # noqa: S603
        [str(SCRIPTS / "deploy.sh")],
        input="not for the server",
        text=True,
        capture_output=True,
        timeout=20,
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "LOG": str(log),
            "DEPLOY_HOST": "server.example.invalid",
            "DEPLOY_USER": "deployer",
            "DEPLOY_SSH_KEY": "invented-secret",
            "DEPLOY_KNOWN_HOSTS": "invented-host-key",
            **overrides,
        },
    )
    if not log.exists():
        return result, None, None
    return result, log.read_text().splitlines(), (tmp_path / "log.stdin").read_text()


def test_deploy_asks_for_the_update_and_sends_nothing_else(tmp_path):
    result, arguments, stdin = run_deploy_script(tmp_path)
    assert result.returncode == 0, result.stderr
    # A script sent as an argument or on stdin would need a key that can open a shell.
    assert arguments[-2:] == ["deployer@server.example.invalid", "portfolio-digest-update"]
    assert stdin == ""
    assert "StrictHostKeyChecking=yes" in arguments
    assert "invented-secret" not in "\n".join(arguments) + result.stdout + result.stderr


@pytest.mark.parametrize(
    "overrides",
    [
        {"DEPLOY_HOST": "server.example.invalid; reboot"},
        {"DEPLOY_HOST": "server example"},
        {"DEPLOY_USER": "-oProxyCommand"},
        {"DEPLOY_USER": "deployer@elsewhere"},
    ],
)
def test_deploy_refuses_an_ambiguous_host_or_user(tmp_path, overrides):
    result, arguments, _ = run_deploy_script(tmp_path, **overrides)
    assert result.returncode == 2
    assert arguments is None


def test_shell_scripts_pass_shellcheck():
    shellcheck = shutil.which("shellcheck")
    if shellcheck is None:
        pytest.skip("shellcheck is installed by the verification environment")
    scripts = [*SCRIPTS.glob("*.sh"), *SCRIPTS.glob("db-init/*.sh")]
    result = subprocess.run(  # noqa: S603
        [shellcheck, *map(str, scripts)],
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
