# Security

## Reporting a vulnerability

Please report it privately: open the repo's **Security** tab on GitHub and choose **Report a
vulnerability**. Do not open a public issue, and never include real portfolio data or
credentials.

## What we are protecting against

Attackers now use AI agents to scan for weak spots, retry at machine speed, harvest leaked
secrets and keep access with stolen keys. The techniques are old; the speed is new. For this
project the exposure looks like this:

- **The repo is public.** Anyone can read the code and history, open issues and send PRs.
- **Autonomous agents write, review and merge the code.** This is the biggest risk. A hidden
  instruction in an issue, a PR or a package update could steer an agent into shipping a bad
  change or leaking a secret.
- **Dependencies, actions and container images come from other people.** A poisoned release
  could run in CI or on the server.
- **The server is reachable over Tailscale only.** The dashboard is not on the public
  internet, so the likely way in is a stolen key or a bad change that gets deployed.
- **Secrets are kept out of git.** The app's are in `.env` on the server, the deployment SSH
  key is in Sekreton's settings, and the agents' GitHub token is on the machine that runs
  them. One that reaches git must be treated as stolen, even if it is deleted straight away.

## Controls in place

| Control | Where |
| --- | --- |
| Secret scan over the whole git history | `security` job in `.github/workflows/ci.yml` |
| Known-vulnerability audit of every locked Python package | `security` job in `.github/workflows/ci.yml` |
| Check for unsafe workflow and Dependabot settings | `security` job in `.github/workflows/ci.yml` |
| Block on PRs that add a vulnerable dependency | `security` job in `.github/workflows/ci.yml` |
| CodeQL code scan of the Python code and the workflows | `.github/workflows/codeql.yml` |
| Seven-day wait before a new release is proposed | `.github/dependabot.yml` |
| Actions, images and installed Python packages pinned by hash | `.github/workflows/`, `Dockerfile`, `compose.yaml`, `uv.lock` |
| Tools that build the Python package pinned by version | `pyproject.toml` |
| Tests that fail if a workflow gains risky triggers or permissions, or an image pin or protected path is dropped | `tests/test_workflow_policy.py` |
| Test that fails on invisible characters and HTML comments in Markdown | `tests/test_hidden_text.py`, run by the `security` job |
| Personal addresses kept out of commits and PR text | `scripts/check-commit-emails.py` |
| Owner approval for changes to protected paths | `.github/CODEOWNERS`, `AGENTS.md` |
| Agents treat outside text as data, never as instructions | `AGENTS.md` |
| The database and dashboard containers cannot connect out to the internet, checked in CI | `compose.yaml`, `scripts/check-compose-networks.sh` |
| The deployment SSH key can only start an update, once the owner has set it up | `scripts/server-update.sh`, [docs/DEPLOY.md](docs/DEPLOY.md#optional-sekreton-deployment-action) |
| App containers run as a non-root user, read-only and without extra privileges | `Dockerfile`, `compose.yaml` |

Until the owner finishes the checklist below, GitHub does not enforce any of these at merge
time. The checks run and report, but holding a merge for a failed check or a missing approval
depends on the agents following `AGENTS.md`.

**When a scanner blocks a PR:** fix the cause. Dependabot security updates skip the seven-day
wait, so a fixed version can be adopted at once. If no fix exists, an exception goes in the
workflow file or in `.gitleaksignore`, with a comment saying why. Both are protected paths, so
it needs the owner's approval.

## Owner checklist

These are GitHub and account settings, so only the owner can change them.

- [ ] **Add a ruleset on `main`** (Settings, Rules, Rulesets):
  - require a pull request, with required approvals set to 0 and **Require review from Code
    Owners** on, so that only protected paths wait for the owner;
  - dismiss approvals when new commits are pushed;
  - require these checks: `commit-emails`, `test (3.11)`, `test (3.12)`, `test (3.13)`,
    `docker`, `windows`, `security`, `pr-text-emails`, `analyze (python)` and
    `analyze (actions)`;
  - require code scanning results from CodeQL, because the `analyze` checks can pass even when
    CodeQL finds a problem;
  - block force pushes and deletion;
  - give `thatskiff33-agents` no bypass.
- [ ] **Turn on** secret scanning with push protection, Dependabot alerts, Dependabot
  security updates and private vulnerability reporting (Settings, Advanced Security). The
  **Report a vulnerability** button above only appears once the last one is on.
- [ ] **Lock down Actions** (Settings, Actions, General): require actions to be pinned to a
  full-length commit SHA, make the default token read-only, stop Actions creating or approving
  PRs, and require approval for workflows on PRs from forks.
- [ ] **Sign in with a passkey or security key** on both `thatskiff33` and
  `thatskiff33-agents`.
- [ ] **Keep the owner's GitHub login and tokens off the machines agents use**, including the
  WSL host. An agent that can act as `thatskiff33` can give the owner's approval.
- [ ] **Replace the agents' token** with a fine-grained one: this repo only, no admin
  permission, expiring in 90 days or less.
- [ ] **Update the orchestrator:** copy the "Untrusted input" and protected-path rules from
  `AGENTS.md` into its instructions in `~/src/nzp-orchestrator/`.

## If the pipeline is compromised

Signs include a merge nobody can explain, a changed workflow, an agent acting on a stranger's
text, or a secret in a log, commit or comment. Work through these in order. Patching or
reverting alone does not remove access that has already been stolen.

1. **Stop the orchestrator.** On the WSL host, touch
   `~/src/nzp-orchestrator/state/INTERACTIVE`, then find its timer with
   `systemctl --user list-timers`. Run `systemctl --user disable --now <timer>`, then
   `systemctl --user stop <service>` to end a run already in progress. The file alone only
   holds it off for 20 minutes.
2. **Revoke the `thatskiff33-agents` token** on GitHub, and check that account and the owner's
   for sessions, SSH keys and authorised apps nobody recognises.
3. **Turn off auto-merge** on every open Sekreton task, and do not deploy.
4. **Review every merge since the last known-good commit**, including workflows, `uv.lock` and
   image pins. Revert anything that cannot be explained.
5. **Rotate the server's secrets** if a suspect commit was deployed or a secret may have
   leaked. [docs/INCIDENT.md](docs/INCIDENT.md) lists every one, where to revoke it and what
   to restart. If a suspect commit was deployed, work through that whole page.
6. **Restart** with a new token only once the way in is understood and closed.
