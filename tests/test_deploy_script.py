"""Exercise both halves of a deployment, and the guide's steps by hand, with stand-in commands."""

import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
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
  'compose build '*) if [ -f release ]; then cat release >> "$LOG"; fi ;;
  'compose ps --all --quiet web') printf '%s' "$WEB_CONTAINER" ;;
  'compose exec -T db psql '*' -Atc '*) echo invented-revision ;;
  'compose exec -T db p'*) cat >> "$LOG.database" ;;
  'compose run --rm '*'--entrypoint sh backup -c '*) cat > "$METADATA" ;;
esac
if [ -n "$FAIL" ]; then
  case "$*" in *"$FAIL"*) exit 1 ;; esac
fi
""",
        "systemctl": """printf 'systemctl %s\n' "$*" >> "$LOG"\n""",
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


FIRST_UPDATE = "First update to separate networks"
ROLLBACK = "Failed-migration rollback"
UPDATE_AGAIN = "Updating again after a rollback"


def guide_section(heading):
    guide = (ROOT / "docs/DEPLOY.md").read_text()
    return re.split(r"\n##+ ", guide.split(f"# {heading}\n")[1])[0]


def commands_in(text):
    blocks = re.findall(r"^ *```sh\n(.*?)^ *```$", text, re.M | re.S)
    return "".join(map(textwrap.dedent, blocks))


def guide_steps(heading):
    """The commands of each numbered step in one section of docs/DEPLOY.md."""
    steps = re.split(r"^(\d+)\. ", guide_section(heading), flags=re.MULTILINE)[1:]
    assert steps[::2] == [str(n) for n in range(1, len(steps) // 2 + 1)]
    return [commands_in(step) for step in steps[1::2]]


def first_update_steps():
    return guide_steps(FIRST_UPDATE)


def step_with(command, heading=FIRST_UPDATE):
    (number,) = (n for n, step in enumerate(guide_steps(heading)) if command in step)
    return number


def follow(deployment, steps, container="", fail=""):
    """Paste steps into one shell, as the owner would, in a home folder holding the checkout."""
    root, bin_dir = deployment
    home = root / "home"
    if not home.exists():
        home.mkdir()
        (home / "portfolio-digest").symlink_to(root)
        (root / "scripts").mkdir()
        for name in ("server-update.sh", "check-compose-networks.sh"):
            shutil.copy(SCRIPTS / name, root / "scripts" / name)
    log = root / "log"
    log.unlink(missing_ok=True)
    result = subprocess.run(  # noqa: S603
        [SH, "-c", "\n".join(["cd ~/portfolio-digest", *steps])],
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        umask=0o077,
        timeout=20,
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(home),
            "LOG": str(log),
            "METADATA": str(root / "metadata"),
            "WEB_CONTAINER": container,
            "FAIL": fail,
        },
    )
    return result, log.read_text().splitlines() if log.exists() else []


@pytest.mark.parametrize("container", ["", "running-web"])
def test_first_update_by_hand_does_what_the_script_does(deployment, container):
    _, by_hand = follow(deployment, first_update_steps(), container=container)
    shutil.rmtree(deployment[0] / "home")
    shutil.rmtree(deployment[0] / "scripts")
    (deployment[0] / "log").unlink()
    result, by_script = deploy(deployment, container=container)
    assert result.returncode == 0, result.stderr

    def changes(log):
        starts = ("git restore", "git pull", "compose build", "compose stop", "compose up")
        starts += ("compose run --rm migrate", "compose run --rm backup")
        # The network check, which only the guide runs, uses a throwaway dashboard container.
        return [line for line in log if line.startswith(starts) and line != "compose build web"]

    assert changes(by_hand) == changes(by_script)


@pytest.mark.parametrize("fail", ["", "git-pull"])
def test_first_update_keeps_the_private_schedule(deployment, fail):
    root = deployment[0]
    save, fetch = step_with("cp schedules.toml ~/"), step_with("git restore schedules.toml")
    assert fetch == save + 1
    steps = first_update_steps()
    result, log = follow(deployment, steps[save : fetch + 1], fail=fail)
    assert "schedule saved" in result.stdout
    assert "git restore schedules.toml" in log and "git pull --ff-only origin main" in log
    assert (root / "schedules.toml").read_text() == "private schedule"
    assert (root / "schedules.toml").stat().st_mode & 0o777 == 0o644
    assert (root / "home/schedules.toml.private").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("saved", [None, "an older copy"])
def test_first_update_leaves_an_unsaved_schedule_alone(deployment, saved):
    root = deployment[0]
    save, fetch = step_with("cp schedules.toml ~/"), step_with("git restore schedules.toml")
    steps = first_update_steps()
    follow(deployment, [])
    if saved:
        (root / "home/schedules.toml.private").write_text(saved)
    # With no saved copy, the owner skipped straight to the next step.
    result, log = follow(deployment, steps[save : fetch + 1] if saved else [steps[fetch]])
    assert "schedule saved" not in result.stdout
    assert log == ["git diff --stat"]
    assert (root / "schedules.toml").read_text() == "private schedule"


@pytest.mark.parametrize("failure", ["compose run --rm migrate", "compose run --rm migrate health"])
def test_first_update_step_that_migrates_cannot_start_services(deployment, failure):
    step = first_update_steps()[step_with("migrate health")]
    result, log = follow(deployment, [step], container="running-web", fail=failure)
    assert result.returncode != 0
    assert log[0] == "compose run --rm migrate"
    assert all(line.startswith("compose run --rm migrate") for line in log)


STAMP = "20261228T000000Z"


def git(root, *arguments):
    identity = ["-c", "user.name=Invented", "-c", "user.email=invented@example.invalid"]
    command = [shutil.which("git"), "-C", str(root), *identity, *arguments]
    result = subprocess.run(  # noqa: S603
        command, check=True, text=True, capture_output=True, timeout=20
    )
    return result.stdout.strip()


@pytest.fixture(params=["same schedule", "different schedule"])
def failed_update(deployment, request):
    """A real checkout on the new release of `main`, holding the owner's schedule and a backup."""
    root, bin_dir = deployment
    (bin_dir / "git").unlink()
    private = (root / "schedules.toml").read_text()
    commits = []
    git(root, "init", "-q", "-b", "main")
    for release in ("old", "new"):
        differs = release == "new" and request.param == "different schedule"
        (root / "release").write_text(f"built the {release} release\n")
        (root / "schedules.toml").write_text("new public" if differs else "public")
        git(root, "add", "release", "schedules.toml")
        git(root, "commit", "-q", "-m", release)
        commits.append(git(root, "rev-parse", "HEAD"))
    origin = root / "origin.git"
    git(root, "clone", "-q", "--bare", str(root), str(origin))
    git(root, "remote", "add", "origin", str(origin))
    (root / "schedules.toml").write_text(private)
    (root / "schedules.toml").chmod(0o644)
    backups = root / "backups"
    backups.mkdir()
    (backups / f"pre-update-{STAMP}.txt").write_text(f"{commits[0]}\ninvented-revision\n")
    (backups / f"portfolio-{STAMP}.dump").write_text("the old data")
    return deployment, *commits


def filled_in(commands):
    return commands.replace("YYYYMMDDTHHMMSSZ", STAMP)


def assert_schedule_kept(root):
    assert (root / "schedules.toml").read_text() == "private schedule"
    assert (root / "schedules.toml").stat().st_mode & 0o777 == 0o644


def test_rollback_returns_to_the_old_release_and_its_data(failed_update):
    deployment, old, _ = failed_update
    root = deployment[0]
    every_block = filled_in(commands_in(guide_section(ROLLBACK)))
    result, log = follow(deployment, [every_block], container="stopped-web")
    # The images must come from the old release, or its database would meet the new code.
    assert "built the old release" in log, result.stderr
    assert "built the new release" not in log
    assert git(root, "rev-parse", "HEAD") == old
    assert_schedule_kept(root)
    assert not list((root / "home").glob("schedules.toml*")), "step 15 removes both saved copies"
    changes = [
        "compose stop scheduler web backup",
        "compose build migrate scheduler web",
        "compose up -d --no-deps --wait db",
        "--single-transaction",  # the reset
        "pg_restore -U portfolio --single-transaction",
        "compose run --rm migrate health",
        "compose up -d --no-deps db backup scheduler web",
    ]
    positions = [next(n for n, line in enumerate(log) if text in line) for text in changes]
    assert positions == sorted(set(positions))
    assert "compose run --rm migrate" not in log
    database = (root / "log.database").read_text()
    assert database.index("DROP SCHEMA public CASCADE") < database.rindex("the old data")


def test_rollback_after_a_failed_migrate_leaves_the_database_alone(failed_update):
    deployment, old, _ = failed_update
    text = guide_section(ROLLBACK)
    numbers = re.search(r"Do steps 1 to (\d+), then (\d+) to (\d+)", text)
    last, resume, end = map(int, numbers.groups())
    steps = guide_steps(ROLLBACK)
    assert end == len(steps)
    chosen = [filled_in(step) for step in steps[:last] + steps[resume - 1 :]]
    result, log = follow(deployment, chosen)
    assert "before the update: invented-revision\nnow: invented-revision\n" in result.stdout
    assert git(deployment[0], "rev-parse", "HEAD") == old
    assert not (deployment[0] / "log.database").exists()
    assert log.index("compose run --rm migrate health") < log.index(
        "compose up -d --no-deps db backup scheduler"
    )


def test_rollback_changes_nothing_when_the_checkout_is_refused(failed_update):
    deployment, _, new = failed_update
    root = deployment[0]
    (root / "release").write_text("an edit that git will not overwrite")
    checkout = step_with("git checkout", ROLLBACK)
    steps = [filled_in(step) for step in guide_steps(ROLLBACK)[: checkout + 1]]
    result, log = follow(deployment, steps)
    assert "old release ready" not in result.stdout
    assert git(root, "rev-parse", "HEAD") == new
    assert_schedule_kept(root)
    # With the checkout refused, nothing later in the same block may touch the app.
    assert "docker" not in guide_steps(ROLLBACK)[checkout]
    assert "old release ready" in guide_steps(ROLLBACK)[checkout]


def kept_copies(root):
    """The dated copies of the schedule that the rollback keeps, oldest first."""
    return sorted((root / "home").glob("schedules.toml.before-rollback-*"))


@pytest.mark.parametrize("saved", ["an older copy", ""], ids=["out of date", "failed copy"])
def test_rollback_keeps_the_current_schedule_whatever_the_saved_copy_holds(failed_update, saved):
    deployment, _, _ = failed_update
    root = deployment[0]
    checkout = step_with("git checkout", ROLLBACK)
    steps = [filled_in(step) for step in guide_steps(ROLLBACK)[: checkout + 1]]
    follow(deployment, [])
    (root / "home/schedules.toml.private").write_text(saved)
    # Left by an earlier rollback: it must not stop this one from keeping its own copy.
    earlier = root / "home/schedules.toml.before-rollback-20260101T000000Z"
    earlier.write_text("an earlier rollback")
    # The second time is after a lost terminal, when the checkout no longer holds the good one.
    for _ in range(2):
        result, _ = follow(deployment, steps)
        assert "old release ready" in result.stdout
        assert (root / "schedules.toml").read_text() == (saved or "private schedule")
        kept = kept_copies(root)
        assert kept[0].read_text() == "an earlier rollback"
        assert kept[1].read_text() == "private schedule"
        assert kept[1].stat().st_mode & 0o777 == 0o600
        git(root, "restore", "schedules.toml")
    follow(deployment, guide_steps(ROLLBACK)[-1:])
    assert not kept_copies(root), "step 15 removes the copies by the name step 7 gives them"


@pytest.mark.parametrize("heading", [FIRST_UPDATE, ROLLBACK, UPDATE_AGAIN, "Test a restore"])
def test_no_block_discards_a_schedule_that_has_no_saved_copy(failed_update, heading):
    deployment, old, new = failed_update
    root = deployment[0]
    follow(deployment, [])
    blocks = re.findall(r"^ *```sh\n.*?^ *```$", guide_section(heading), re.M | re.S)
    (block,) = (commands_in(text) for text in blocks if "git restore schedules.toml" in text)
    # A stand-in for a full disk or a home folder that cannot be written to.
    no_copies = "umask() { exit 1; }"
    result, _ = follow(deployment, [no_copies, "original=main", f"previous_release={old}", block])
    assert git(root, "rev-parse", "HEAD") == new
    assert_schedule_kept(root)
    assert not re.search("back where it was|old release ready|back on main", result.stdout)


def test_the_whole_backup_is_read_before_the_database_is_emptied():
    """`pg_restore --list` reads only the start of a file, so it accepts one that was cut short."""
    steps = guide_steps(ROLLBACK)
    reset = step_with("DROP SCHEMA", ROLLBACK)
    assert 'pg_restore -f /dev/null < "$dump" && echo "backup can be read"' in steps[reset - 1]
    for name in ("DEPLOY.md", "INCIDENT.md"):
        assert "--list <" not in commands_in((ROOT / "docs" / name).read_text())


def test_testing_a_restore_returns_the_server_to_where_it_was(failed_update):
    deployment, old, new = failed_update
    root = deployment[0]
    text = guide_section("Test a restore")
    assert "steps 6 and 7 of the [rollback]" in text
    assert re.search(r"do\s+steps\s+5,\s+8,\s+9\s+and\s+13\s+to\s+15\s+of\s+the\s+rollback", text)
    rollback = [filled_in(step) for step in guide_steps(ROLLBACK)]
    blocks = re.findall(r"^```sh\n.*?^```$", text, re.M | re.S)
    note, test, back = (
        filled_in(commands_in(block)).replace("<matching-release-commit>", old)
        for block in blocks[1:]
    )
    result, log = follow(deployment, [note, *rollback[5:7], test, "git rev-parse HEAD"])
    assert "to get back: main" in result.stdout and "old release ready" in result.stdout
    assert result.stdout.splitlines()[-1] == old
    assert "built the old release" in log and "built the new release" not in log
    resume = [rollback[n - 1] for n in (5, 8, 9, 13, 14, 15)]
    # The way back may be pasted twice, before step 15 and again after it.
    steps = ["original=main", back, back, *resume, "echo STEP 15 DONE", back]
    result, log = follow(deployment, steps, container="stopped-web")
    before, after = result.stdout.split("STEP 15 DONE\n")
    assert before.count("back where it was") == 2 and after == ""
    assert git(root, "branch", "--show-current") == "main"
    assert git(root, "rev-parse", "HEAD") == new
    assert "built the new release" in log
    assert "compose up -d --no-deps db backup scheduler web" in log
    assert_schedule_kept(root)


@pytest.mark.parametrize("heading", [ROLLBACK, "Restoring", "Test a restore"])
def test_rollback_and_restore_reset_the_database_in_a_block_of_their_own(heading):
    blocks = re.findall(r"^ *```sh\n(.*?)^ *```$", guide_section(heading), re.M | re.S)
    resets = [block for block in blocks if "DROP SCHEMA" in block]
    assert len(resets) == (heading == ROLLBACK), "the reset is written out once, in the rollback"
    for block in resets:
        assert block.count("docker compose") == 1
    for block in blocks:
        assert "git checkout" not in block or "docker" not in block


def test_updating_again_after_a_rollback_records_the_old_release(failed_update):
    deployment, old, new = failed_update
    root = deployment[0]
    follow(deployment, [filled_in(step) for step in guide_steps(ROLLBACK)])
    first = first_update_steps()
    text = guide_section(UPDATE_AGAIN)
    assert re.search(r"run\s+`cd ~/portfolio-digest`.*do\s+steps\s+3\s+to\s+10 ", text, re.S)
    assert "at step 11" in text
    result, _ = follow(deployment, [*first[2:10], *guide_steps(UPDATE_AGAIN), first[10]])
    assert "back on main" in result.stdout, result.stderr
    assert (root / "metadata").read_text().splitlines() == [old, "invented-revision"]
    assert git(root, "branch", "--show-current") == "main"
    assert git(root, "rev-parse", "HEAD") == new
    assert_schedule_kept(root)


def test_first_update_recovers_from_a_terminal_lost_during_the_download(deployment):
    root = deployment[0]
    save, fetch = step_with("cp schedules.toml ~/"), step_with("git restore schedules.toml")
    steps = first_update_steps()
    follow(deployment, [steps[save], "git restore schedules.toml"])
    assert (root / "schedules.toml").read_text() == "public\n"
    section = guide_section(FIRST_UPDATE)
    advice = re.findall(
        r"lost\s+the\s+terminal\s+during\s+step\s+11,.*?`(cp [^`]+)`", section, re.S
    )
    assert len(advice) == 2, "the advice belongs before the steps and in step 10"
    for command in advice:
        (root / "schedules.toml").write_text("public")
        _, log = follow(deployment, [command, steps[fetch]])
        assert "git pull --ff-only origin main" in log
        assert_schedule_kept(root)


def test_no_guide_block_starts_services_after_a_database_change():
    """Pasting one block must never carry on to start the app after a failure in it."""
    guides = "".join((ROOT / "docs" / name).read_text() for name in ("DEPLOY.md", "INCIDENT.md"))
    blocks = re.findall(r"^ *```sh\n(.*?)^ *```$", guides, re.M | re.S)
    risky = [block for block in blocks if "migrate health" in block]
    assert len(risky) >= 4
    for block in risky:
        assert not re.search(r"compose up .*(\$@|scheduler)", block), block


def test_first_update_runs_its_steps_in_a_safe_order():
    ordered = [
        "docker version",
        "stop portfolio-digest-akahu.timer",
        "disable --now portfolio-digest-year-end.timer",
        "backup --once",
        "release.txt",
        "web_enabled=false",
        "git restore schedules.toml",
        "docker compose stop",
        "--wait db",
        "migrate health",
        'docker compose up -d --no-deps "$@"',
        "scripts/check-compose-networks.sh",
        "start portfolio-digest-akahu.timer",
        "docker compose rm -f migrate && docker network rm portfolio-digest_default",
    ]
    positions = [step_with(command) for command in ordered]
    assert positions == sorted(set(positions))
    assert positions[0] == 0


def test_first_update_matches_the_files_it_describes():
    steps = first_update_steps()
    detection = steps[step_with("web_enabled=false")].split("echo ")[0]
    assert detection in (SCRIPTS / "server-update.sh").read_text()
    assert (ROOT / "deploy/systemd/portfolio-digest-akahu.timer").exists()
    assert "\nname: portfolio-digest\n" in (ROOT / "compose.yaml").read_text()
    checks = re.findall(r"^expect ", (SCRIPTS / "check-compose-networks.sh").read_text(), re.M)
    assert len(checks) == 5, "docs/DEPLOY.md tells the owner to look for five lines"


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
