# Deploying on your server

The app runs as its own Docker Compose project, `portfolio-digest`, with its own Postgres
container. It is fully separate from anything else on the server, including any existing
Postgres 18. The dashboard publishes only a loopback or Tailscale host port; the database
is not published. It needs Docker Engine 28.0.0 or later: see
[Container networks](#container-networks).

If a key may have been stolen or the server broken into, go to [INCIDENT.md](INCIDENT.md).

## First install

```sh
git clone https://github.com/thatskiff33/nz-portfolio-digest.git ~/portfolio-digest
cd ~/portfolio-digest
cp .env.example .env
chmod 600 .env
# Fill in both passwords with: openssl rand -hex 32
# Set BACKUP_UID and BACKUP_GID to the output of `id -u` and `id -g`.
nano .env

mkdir -p backups                                 # as your own user, before first start
docker compose up -d db backup
docker compose run --rm --build migrate          # creates the tables
docker compose run --rm migrate health           # should print "OK: ..."
docker compose run --rm migrate portfolio add "Family Trust"
docker compose run --rm migrate prices fetch --backfill
```

If you set `BACKUP_DIR` to somewhere else, create that folder instead. The `backup`
service refuses to start until the folder exists, so a typo cannot quietly send backups
nowhere.

## Prices and exchange rates

The first backfill starts seven calendar days before each instrument's first trade.
To deliberately use a later date, add `--start YYYY-MM-DD`. Normal runs re-read recent
history so corrections from the source replace carried-forward values. Commands are safe to repeat: an existing day is
updated, not duplicated.

```sh
docker compose run --rm migrate prices fetch --backfill
docker compose run --rm migrate prices fetch --backfill --start 2020-01-01
docker compose run --rm migrate prices fetch --instrument NZX:AIR
docker compose run --rm migrate prices check
```

Yahoo symbols are inferred for NZX (`AIR.NZ`), ASX (`BHP.AX`), NASDAQ and NYSE listings.
For a right, renamed code, delisted security or other exception, store an override on the
instrument:

```sh
docker compose run --rm migrate prices symbol NZX:AIRRG AIRRG.NZ
docker compose run --rm migrate prices symbol NZX:AIRRG --clear
```

Yahoo is unofficial, so requests retry with exponential backoff. Missing closes and rates
are carried forward and marked stale. `prices check` exits non-zero and lists missing or
stale days, zero prices, and daily moves over 50 per cent that have no recorded split.
Exchange rates use the database convention that one unit of the foreign currency equals
the stored number of NZ dollars. Yahoo is tried first and the free ECB rates from
Frankfurter are the default fallback. `PRICE_SOURCE` and `FX_SOURCES` in `.env` select the
adapters.

### Stored price convention for the returns engine (#4)

Closes are raw, unadjusted prices in the instrument's major currency units. Yahoo's
`quote.close` is retrospectively split-adjusted, so the adapter reverses all later split
ratios before storing it. Split events are fetched from the earliest stored price or first
trade through the present, even for sold holdings. A new, changed or withdrawn split
triggers a full re-read of that instrument, including rows outside the normal 31-day
refresh window.
After a successful scan, stored split rows absent from the source are removed.
Yahoo currently returns the full chart for this event scan on each run.

A 4-for-1 split therefore stores a pre-split close of $40 and a post-split close of $10.
ADJUSTMENT trades are the single source of quantity changes for the returns engine (#4),
including split units (1 share becomes 4). Split rows are used only for price un-adjustment
and quality checks. Do not apply split rows to quantities or split-adjust these closes
again. Closes are not dividend-adjusted; account for distributions separately.

Yahoo metadata currencies `GBp`, `ZAc` and `ILA` are converted to `GBP`, `ZAR` and
`ILS` by dividing by 100. Missing or mismatched quote currencies fail that source request
rather than storing a price in the wrong units. Malformed or excessively nested JSON
also fails the source request, allowing other instruments and FX fallbacks to continue.

For rows fetched before this convention was introduced, run
`portfolio-digest prices fetch --backfill` once to replace any existing adjusted closes.

### Shared price and report schedule

The `scheduler` container reads `schedules.toml`. This is the one place to change times,
report periods and recipients. Prices run at 11:15 and 18:30 Auckland time. Weekly reports
run Sunday at 20:00 for the preceding seven completed calendar days. Monthly reports run
on the 1st at 19:00 for the previous calendar month. Year-end summaries run on 1 April
at 19:00 for the NZ tax year just ended, one email per NZD portfolio. Weekly and monthly
reports exclude today's unfinished markets.
All schedules use `Pacific/Auckland`, including daylight saving. The 11:15 morning fetch
follows both the US price close and the 17:00 New York FX close in every daylight-saving
combination. The evening fetch refreshes NZX and ASX prices.
Monthly and year-end delivery at 19:00 follows that 18:30 fetch. The startup timing
warning checks schedule order only, not whether the fetch succeeds or finishes.

Existing servers preserve their private `schedules.toml` during deployment. Edit the
`prices-morning` entry there from `at = "10:30"` to `at = "11:15"`. Keep the monthly
and year-end entries at `at = "19:00"`, then restart the scheduler with
`docker compose restart scheduler`. The `at` time is part of the schedule identity,
so restarting after this change can trigger an extra price fetch on the same day.
Price fetches are safe to repeat: existing price and FX rows are updated by their
unique day keys, without duplicates; carried-forward values cannot replace fresh data.

If you previously installed the price systemd timer or the standalone year-end timer used before November 2026, disable
them before starting the container, so each job has just one scheduler:

```sh
systemctl --user disable --now portfolio-digest-prices.timer
# Only if the old year-end timer was installed:
systemctl --user disable --now portfolio-digest-year-end.timer
rm -f ~/.config/systemd/user/portfolio-digest-year-end.{service,timer}
systemctl --user daemon-reload
# After completing the mail settings below:
docker compose up -d --build scheduler
```

Edit schedule times in `schedules.toml`, then `docker compose restart scheduler`.
Keep private report values in the server `.env`: `REPORT_RECIPIENTS` accepts a
comma-separated list of mailbox addresses, and `REPORT_KUMA_PUSH_URL` holds the optional
monitoring push URL. Non-empty environment values override their TOML equivalents.
Empty or whitespace-only environment settings leave TOML values in effect; if the resulting
recipient list is empty, reports use `MAIL_OWNER`. This applies to every report.

To migrate an existing server, move recipients and the monitoring URL from its
`schedules.toml` into these `.env` settings, restore `recipients = []`, and remove
`kuma_push_url` from TOML. Recreate containers after environment changes with
`docker compose up -d --force-recreate scheduler`. Legacy TOML values still work;
any TOML `kuma_push_url` emits a warning recommending `REPORT_KUMA_PUSH_URL`, even when
an environment value overrides it. The warning never includes the URL.
The deploy script continues preserving existing server schedules for compatibility.
Monitoring is pinged only after successful delivery. Monitoring URLs must use HTTPS unless
they point at `localhost`, a loopback address or a Tailscale address (100.64.0.0/10).
Redirects count as a failed ping and are never followed. Ping failures are logged without
the URL and do not fail the send.

An optional `REPORT_PRICES_KUMA_PUSH_URL` in the server `.env` is pinged only after a
scheduled price fetch in which every instrument and rate succeeded. Give that Push monitor
a 26-hour heartbeat. Prices run twice a day, so one missed run stays quiet and a day
without a clean fetch raises an alert. A non-empty value overrides any legacy TOML
`prices_kuma_push_url`, which also emits a warning without the URL. Ping failures are
logged without the URL and do not fail the job.

Each `[[schedules]]` needs a unique `name`, `kind` (`prices` or `report`), `frequency`
(`daily`, `weekly`, `monthly` or `yearly`) and local `at = "HH:MM"`. Weekly schedules use a
lower-case `weekday`; monthly schedules use `day` (1 to 28). Reports use `days` (1 to 3660, default 7)
or `period = "last_month"`. Yearly schedules use `month` (1 to 12) and `day` (1 to 28).
The annual summary uses `period = "tax_year"`. Unknown fields and invalid settings fail
before jobs start.
A time inside the spring clock gap runs at the first valid minute afterwards. A repeated
autumn time runs once, at its first occurrence.

Pending runs live in the `scheduler-state` volume. First startup schedules future jobs;
restarts run one catch-up per schedule for a missed occurrence, retaining its original
report period, then resume future runs. Intervening skipped occurrences are logged.
Each failed job stays pending while other schedules continue. Retries start 30 minutes
after the failed attempt finishes, then wait 60, 120, 240 and at most 360 minutes.
Retry times, failure counts, successful portfolio deliveries and Postmark recipient
checkpoints are saved in the existing
JSON file and survive restarts. A partial instrument price fetch advances with warnings;
if every instrument fails, the price job retries even when FX succeeds. No holdings counts
as success. Alerts still evaluate committed data after partial fetches.
Only configuration or scheduler-state errors stop the process with a non-zero exit.
State writes flush and sync the temporary file before replacing the saved state.
Changing a schedule's timing or kind, or removing it, discards its pending occurrence
with a log entry; unrelated configuration fields preserve it.

A failed job, including a price fetch that finishes with failed
instruments, also sends one operations email through the configured mailer to the report
recipients, or to `MAIL_OWNER` when that list is empty. The optional ntfy or Pushover
push used for alerts is included when it is set. The message names the job and the failing
instrument labels, with the date, and leaves out balances, prices and links. Digits in
job and instrument names are spelt out, so the date is the only numeric text. While the
failure continues, that email is sent at most once every 24 hours. The throttle is stored
in the scheduler state file, next to the pending run the scheduler retries. The next successful
run sends one recovered notice. If the notice cannot be sent, that is logged and the
scheduler continues its delayed retries. Notices are on whenever the mailer is
configured. The `migrate` service mounts the same state volume, so a manual `prices fetch`
or the Akahu sync can persist its once-a-day limit there too. Overlapping standalone
commands share a lock; successful manual fetches also send a recovery notice.

Mail delivery is at least once: a crash after provider acceptance but before saving
state or committing the database can cause a duplicate. Postmark attempts every recipient
and reports only the number of failures. Scheduled retries skip recipients already accepted
for that report or portfolio, including after a restart or alert transaction rollback.
Recipient checkpoints store hashes protected by a random per-install HMAC key, with no
addresses or message contents, and expire when the occurrence completes. The scheduler
state file and its companion `<state-file>.key` file use mode `0600` (owner read/write
only). Keep the key separate from copies of the state file shared for troubleshooting:
a reader with both files can test candidate addresses. Retain the key in private backups
and restore it alongside the state file. A missing or invalid key stops the scheduler;
restore the original key before restarting. Existing unkeyed checkpoints are converted
on startup without losing delivery progress. Manual sends do not use scheduler checkpoints.
SMTP partial refusals can still leave some recipients with the email. Check the provider
before a manual retry. Keep the state volume and run only one scheduler replica.
Inspect it with `docker compose logs scheduler`.
The scheduler writes `/tmp/scheduler-heartbeat` every time around its loop. Compose
reports it healthy while that file is less than 30 minutes old, so a slow price fetch
does not look like a crash. The migrate, scheduler and web containers have a read-only
root filesystem, no extra capabilities and a 512 MB memory cap. `/tmp` is writable, and
so is the scheduler state volume.

### Systemd user timers

The Akahu sync uses a systemd user timer, separate from the shared Compose price and
report scheduler. Enable lingering so user timers keep running while you are logged out:

```sh
loginctl enable-linger $USER
```

Install only the Akahu units from `deploy/systemd/`; see [Akahu setup](AKAHU.md#nightly-run-and-monitoring).
Archived price units in `deploy/legacy/` are historical reference only. Keep them disabled.

## Email reports

### Gmail (default)

Enable Google 2-Step Verification on the sending account. In Google Account → Security →
App passwords (or https://myaccount.google.com/apppasswords), create an app password named
"Portfolio digest". If App passwords is unavailable, the account administrator may block
it; use another mail provider. Put the generated app password, without grouping spaces,
in the server's private `.env`, never the normal account password:

```dotenv
MAILER=gmail
MAIL_FROM=digest@example.invalid
MAIL_OWNER=owner@example.invalid
GMAIL_SMTP_USERNAME=digest@example.invalid
GMAIL_APP_PASSWORD=<app password, server only>
```

Use the authenticated Gmail address as `MAIL_FROM`, or a verified Gmail send-as alias.
Delivery uses Gmail SMTP on port 587 with STARTTLS and certificate verification. Outgoing
mail settings are separate from the read-only OAuth credentials used by the ASB importer.

### Postmark

Verify the sender/domain in Postmark. Set `MAILER=postmark`, `MAIL_FROM`, `MAIL_OWNER` and
`POSTMARK_SERVER_TOKEN` (the Server API token, not the account token). Delivery uses the
HTTPS email API with both HTML and plain text, plus the year-end CSV attachment.
The first recipient is in To; additional recipients are in Bcc. SMTP and SES use private envelope recipients.

### AWS SES

Verify the sender identity in your chosen SES region. In the SES sandbox, verify recipients
too, or request production access. Set `MAILER=ses`, `AWS_REGION`, `MAIL_FROM` and `MAIL_OWNER`.
For SMTP, create SES SMTP credentials and set `SES_SMTP_USERNAME` and `SES_SMTP_PASSWORD`.
These are different from IAM API keys. SMTP uses STARTTLS on port 587.

Alternatively set `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, plus `AWS_SESSION_TOKEN`
for temporary credentials. Supplying the access key selects the boto3 SES API instead of
SMTP. Grant only `ses:SendRawEmail` for the sending identity. Do not set API keys when
using SES SMTP. Provider errors never print credentials or email contents.

### Other SMTP servers

Set `MAILER=smtp`, `SMTP_HOST`, `SMTP_PORT`, `MAIL_FROM` and `MAIL_OWNER`. Authentication
uses optional `SMTP_USERNAME` and `SMTP_PASSWORD`. `SMTP_TLS=starttls` is the default;
use `SMTP_TLS=ssl` with port 465 for implicit TLS. Certificate verification is always on.

### Send and preview

```sh
docker compose run --rm migrate report send-now --schedule weekly
# Preview locally, without loading mail credentials or making any outbound calls:
portfolio-digest report send-now --schedule weekly --dry-run --out report.html
# Docker: mount a private writable directory (owned by uid 10001) to retrieve previews:
docker compose run --rm -v "$PWD/previews:/previews" migrate report send-now \
  --schedule monthly --dry-run --out /previews/report.html
```

Dry-run writes `report.html` and `report.txt`, plus CSV for year-end reports.
On POSIX, all preview files are created with mode `0600` (owner read/write only), and
existing preview files are tightened to that mode before overwriting. Windows uses its
ordinary file permissions. Keep the output directory private and real previews out of git.
The email uses inline styles and table layout, including a table-based value chart that
works without downloading images. Each market has the requested Sharesight-style columns
and subtotals, followed by the portfolio total. Missing price/FX data fails the entire
report with a non-zero exit instead of quietly omitting a holding. Stored stale data can
be used but is flagged. A failed send also exits non-zero and never pings monitoring.

For year-end delivery, use `--schedule year-end`. Its preview writes one
`report-portfolio-ID.html`, `.txt` and `.csv` per portfolio. It uses the same mail
settings, recipients and preview boundary as weekly/monthly delivery. The CSV is attached
for Gmail, SMTP, Postmark and SES. Explicit historical years remain available through
`year-end --portfolio NAME --year YYYY`; see the [summary guide](YEAR-END.md).

When upgrading an existing server, the deploy action preserves its private schedule.
Add this entry to that file if it is missing, then restart the scheduler:

```toml
[[schedules]]
name = "year-end"
kind = "report"
frequency = "yearly"
month = 4
day = 1
at = "19:00"
period = "tax_year"
```

If migrating SMTP settings from the standalone year-end timer used before November 2026, use `MAILER=smtp`, move `SMTP_SENDER` to
`MAIL_FROM` and `SMTP_RECIPIENT` to `MAIL_OWNER`. Retain the host, port and authentication
settings, then remove the two obsolete variables. The annual systemd units have been
removed; the deploy script disables an installed legacy year-end timer before restarting
the scheduler. The [first update](#first-update-to-separate-networks) by hand has a step for it.

Annual catch-up retains the due occurrence's tax year, even if the scheduler restarts
in a later year. Delivery continues after a failed portfolio and records each successful
portfolio in the scheduler JSON file, scoped to the schedule and original due time.
Retries skip recorded portfolios; these records are cleared when the occurrence advances.
Monitoring is pinged only after every portfolio succeeds. Manual reruns send again.
Check the provider after an uncertain send, since a crash before checkpointing or partial
recipient acceptance can still cause duplicate email. The 19:00 delivery follows the
18:30 fetch, but source failures can still leave stale observations. Inspect
carried-forward flags and refresh through 31 March before a manual rerun if needed.

The email model uses the shared period engine in `returns.py` through `returns_loader`,
documented in [RETURNS.md](RETURNS.md). It combines all portfolios by listing in NZD.
The first email date is inclusive: its opening close is the preceding day. To compare
with the CLI, use that opening date in `--period OPENING:END`. Capital, net dividends,
currency gains and total returns use exactly the same FIFO results as the CLI.
Gross dividends, withholding tax and imputation credits are shown separately;
imputation is excluded from the default total return. Foreign portfolio broker FX
is translated to NZD using stored FX for the transaction date. Split and DRP handling
also comes from the shared engine. Record DRP reinvestments at their actual price.


## Private data retention

Keep Akahu snapshots for two years as the recommended default. They contain private
financial data in the database; review retention and remove older snapshots manually
when appropriate. No automatic snapshot deletion is configured.

Every Compose service rotates `json-file` container logs at 10 MB, retaining at most
three files per container. HTTP transport INFO logs are suppressed to avoid recording
holding symbols and request timestamps. Recreate containers to apply logging changes.
Keep database backups and any separately exported logs private as well.

## Updating

Once a server has separate container networks, every update by hand is the three steps below.
To find out, run `docker network ls`. If it lists `portfolio-digest_default`, do
[First update to separate networks](#first-update-to-separate-networks) instead, once. If the last
update was rolled back, use [Updating again after a rollback](#updating-again-after-a-rollback).

1. If you use the Akahu timer, stop it, so that a sync cannot start halfway through:

    ```sh
    systemctl --user stop portfolio-digest-akahu.timer
    ```

2. Run the update, as the user that owns the checkout:

    ```sh
    cd ~/portfolio-digest
    scripts/server-update.sh && echo "update finished"
    ```

    It must end with `update finished`. If it does not, read the last lines. A failure in
    `migrate` or its health check leaves scheduler and web stopped: use
    [Failed-migration rollback](#failed-migration-rollback). If `docker compose ps` still shows
    the scheduler running, nothing was stopped: fix the cause and run the script again.

3. Start the Akahu timer again, only if the update finished:

    ```sh
    systemctl --user start portfolio-digest-akahu.timer
    ```

Always use the script rather than typing its commands. It takes a lock, so two updates cannot
overlap, and commands typed by hand do not take that lock. It also takes the backup, saves the
release details beside it as `pre-update-<time>.txt`, keeps your private `schedules.toml`, and
retires the old year-end timer. Afterwards, add any newly documented schedule entries.

### First update to separate networks

Do this once, on a server set up when every container shared one network. It cannot be done
with `scripts/server-update.sh`, because the server does not have that script yet.

**Read this page on GitHub, not on the server.** The server's copy is still the old one until
step 11.

Sign in as the user that owns `~/portfolio-digest` and stay in one terminal. Paste one block at
a time, and go on only when you see what the step describes. No container is stopped before
step 13, so if an earlier step fails the app is still running: start the Akahu timer again
(step 19) and look into it.

If you lose the terminal, run `cd ~/portfolio-digest` in a new one. Up to step 8, start again from
step 6. After that, run step 9 again and carry on where you were. If you lost the terminal during
step 11, the saved copy is the right one: run `cp ~/schedules.toml.private schedules.toml`, then
step 11 again.

1. **Check the version of Docker.**

    ```sh
    docker version --format '{{.Server.Version}}'
    ```

    You should see 28.0.0 or higher. If it is lower, upgrade Docker first, which restarts every
    container on the server, then begin again. [Container networks](#container-networks) says
    why.

2. **Check that the server is ready.**

    ```sh
    cd ~/portfolio-digest
    docker network ls --filter name=portfolio-digest_default
    git branch --show-current
    git status --short
    ```

    You should see a line naming `portfolio-digest_default`, then `main`, then either nothing or
    ` M schedules.toml`. If the network is missing, this update is already done: use the steps
    in [Updating](#updating). If another file is listed, find out why before going on.

3. **See which timers are installed.**

    ```sh
    systemctl --user list-unit-files 'portfolio-digest-*'
    ```

    `0 unit files listed` means there are none: skip steps 4, 5 and 19.

4. **Stop the Akahu timer, if step 3 listed it,** so that a sync cannot start halfway through.

    ```sh
    systemctl --user stop portfolio-digest-akahu.timer
    systemctl --user is-active portfolio-digest-akahu.timer portfolio-digest-akahu.service
    ```

    You should see `inactive` twice. `failed` on the second line is also fine: it is about an
    earlier sync. `activating` means a sync is running, so wait and run the second line again.
    If the server restarts before step 19, the timer comes back, so stop it again.

5. **Retire the old year-end timer, if step 3 listed it.** The scheduler container does its job
    now, so it is not started again.

    ```sh
    systemctl --user disable --now portfolio-digest-year-end.timer
    rm -f ~/.config/systemd/user/portfolio-digest-year-end.service \
      ~/.config/systemd/user/portfolio-digest-year-end.timer
    systemctl --user daemon-reload
    systemctl --user list-unit-files 'portfolio-digest-*'
    ```

    The list should no longer show `portfolio-digest-year-end`. If it shows
    `portfolio-digest-prices.timer`, turn that off too, with
    `systemctl --user disable --now portfolio-digest-prices.timer`.

6. **Note the release and database revision you are on.**

    ```sh
    previous_release=$(git rev-parse HEAD)
    previous_revision=$(docker compose exec -T db psql -U portfolio -d portfolio -Atc \
      'SELECT version_num FROM alembic_version' </dev/null)
    echo "release: $previous_release, database: $previous_revision"
    ```

    You should see a code after each name. If either is blank, stop.

7. **Take a backup.**

    ```sh
    docker compose run --rm backup --once
    ```

    You should see `backup: wrote /backups/portfolio-<time>.dump`. Stop if you do not.

8. **Save the codes from step 6 beside that backup.** A rollback needs both.

    ```sh
    printf '%s\n%s\n' "$previous_release" "$previous_revision" |
      docker compose run --rm -T --entrypoint sh backup -c '
        umask 077
        newest=$(ls -t /backups/portfolio-*.dump | head -n 1)
        cat > "${newest%.dump}.release.txt"
        ls "${newest%.dump}.release.txt"
      '
    ```

    You should see the name of the backup from step 7, ending in `.release.txt`.

9. **Check whether you use the dashboard.** An existing container, even a stopped one, or a
    password in `.env` means yes. This reads `.env` without running or printing it, in the same
    way as `scripts/server-update.sh`.

    ```sh
    web_enabled=false
    web_container=$(docker compose ps --all --quiet web)
    if [ -n "$web_container" ]; then
        web_enabled=true
    elif [ -f .env ] && awk '
        /^[[:space:]]*(export[[:space:]]+)?DASHBOARD_PASSWORD[[:space:]]*=/ {
            value = $0
            sub(/^[^=]*=[[:space:]]*/, "", value)
            sub(/[[:space:]]+$/, "", value)
            quote = substr(value, 1, 1)
            if (quote == "\042" || quote == "\047") {
                value = substr(value, 2)
                end = index(value, quote)
                if (end) value = substr(value, 1, end - 1)
            } else {
                sub(/[[:space:]]+#.*/, "", value)
                if (value ~ /^#/) value = ""
            }
            enabled = length(value) > 0
        }
        END { exit !enabled }
    ' .env; then
        web_enabled=true
    fi
    echo "web_enabled=$web_enabled"
    ```

    You should see `web_enabled=true` if you use the dashboard, and `web_enabled=false` if not.

10. **Save your private schedule** outside the checkout, where only you can read it.

    ```sh
    test -e ~/schedules.toml.private || (umask 077; cp schedules.toml ~/schedules.toml.private)
    cmp schedules.toml ~/schedules.toml.private && echo "schedule saved"
    ```

    You should see `schedule saved`. If it says the files differ, a saved copy was already there
    and has been left alone. If you lost the terminal during step 11, the saved copy is the right
    one: run `cp ~/schedules.toml.private schedules.toml`, then step 11 again. Otherwise work out
    which file has your settings, move the older copy out of the way, and run this step again.

11. **Get the new release, then put your schedule back.** This does nothing unless step 10
    worked, and puts your schedule back even if the download fails. The scheduler runs as another
    user, so it needs mode `0644` to read the file.

    ```sh
    if cmp schedules.toml ~/schedules.toml.private; then
      git restore schedules.toml && git pull --ff-only origin main
      cp ~/schedules.toml.private schedules.toml && chmod 0644 schedules.toml
    fi
    ls scripts/server-update.sh
    git diff --stat
    ```

    You should see a list of changed files, then `scripts/server-update.sh`. After that comes
    `schedules.toml` if yours differs from the repository's, and nothing else. If it says that
    the files differ, nothing was downloaded: go back to step 10. If it only says
    `No such file or directory`, the download failed: fix that and run this step again.

    `git diff schedules.toml` shows the differences. Lines starting with `-` are only in the
    repository's version. Add any schedule there that yours is missing.

12. **Build the new images.** The app keeps running while this works.

    ```sh
    set -- migrate scheduler
    if [ "$web_enabled" = true ]; then set -- "$@" web; fi
    docker compose build "$@" && echo "build finished"
    ```

    You should see `build finished`. If not, stop here: the old containers are still running.

13. **Stop the scheduler and dashboard.** The dashboard is unavailable from here to step 16.

    ```sh
    docker compose stop scheduler web && echo "stopped"
    ```

    You should see `stopped`.

14. **Move the database to its new network.** It restarts once. `migrate` cannot reach it until
    this is done.

    ```sh
    docker compose up -d --no-deps --wait db && echo "database ready"
    ```

    You should see `database ready`.

15. **Update the database and check it.**

    ```sh
    docker compose run --rm migrate && docker compose run --rm migrate health
    ```

    You should see `Database is at revision ...`, then a last line starting with
    `OK: portfolio-digest`. **If you do not, stop. Do not do step 16.** Leave the scheduler and
    dashboard stopped and use [Failed-migration rollback](#failed-migration-rollback).

16. **Start everything, only if step 15 ended with `OK`.**

    ```sh
    set -- db backup scheduler
    if [ "$web_enabled" = true ]; then set -- "$@" web; fi
    docker compose up -d --no-deps "$@" && echo "started"
    ```

    You should see `started`. After a minute, `docker compose ps` should say `healthy` beside
    `db`, `backup`, `scheduler` and, if you use it, `web`.

17. **Check the networks.**

    ```sh
    scripts/check-compose-networks.sh
    ```

    You should see five lines starting with `ok:`. If any says `FAILED`, leave the app running,
    look into that line, and do not do step 20 until it is fixed.

18. **Open the dashboard,** if you use it, at its usual address. You have to sign in again,
    because the restart ended every session.

19. **Start the Akahu timer again,** if you stopped it in step 4.

    ```sh
    systemctl --user start portfolio-digest-akahu.timer
    systemctl --user is-active portfolio-digest-akahu.timer
    ```

    You should see `active`. If the update ran past 03:15, the missed sync starts straight away.

20. **Remove the old network,** and first the stopped `migrate` container that may still point
    to it.

    ```sh
    docker compose rm -f migrate && docker network rm portfolio-digest_default
    ```

    You should see `portfolio-digest_default` on the last line. `No stopped containers` before it
    is fine. If Docker says the network is still in use,
    `docker network inspect portfolio-digest_default` names the container that is using it.

21. **Delete the saved schedule** once `schedules.toml` is how you want it.

    ```sh
    rm ~/schedules.toml.private
    ```

    You should see nothing. The update is finished. From now on, use the steps in
    [Updating](#updating).

If you ever stop the app, bring it back with `docker compose up -d db backup scheduler`, adding
`web` if you use the dashboard. Do not use `docker compose start`: it needs a finished `migrate`
container, which step 20 removes and `up` makes again.

### Failed-migration rollback

Use this when an update stopped at `migrate` or at the health check after it. It returns the
server to the release it was on. Which steps you need depends on what failed:

- **`migrate` itself failed**, so you never saw `Database is at revision`. Its change was undone
  and your data is as it was. Do steps 1 to 9, then 13 to 15. Do not reset the database.
- **`migrate` finished, but the health check failed.** The database has changed, and the old
  release cannot use it, so the backup from before the update has to go back. Do every step.

Step 9 checks which of these it was. Paste one block at a time, and go on only when you see what
the step describes. If you lose the terminal, run `cd ~/portfolio-digest` in a new one, do steps 4
and 5 again, then carry on where you were.

Do not use `git pull` or run `migrate` during a rollback: both move to newer code or a newer
database, which may not match the backup.

1. **Stop the Akahu timer,** if you use it.

    ```sh
    systemctl --user stop portfolio-digest-akahu.timer
    ```

    You should see nothing.

2. **Stop everything that uses the database.**

    ```sh
    cd ~/portfolio-digest
    docker compose stop scheduler web backup && echo "stopped"
    ```

    You should see `stopped`.

3. **Find the notes and the backup from just before the update.** If `BACKUP_DIR` in `.env` is
   another folder, use that instead of `backups` here and in step 4.

    ```sh
    ls -t backups/*.txt backups/*.dump | head
    ```

    You should see the newest files first. The notes end in `.release.txt` if you did the first
    update by hand, or are called `pre-update-<time>.txt` if you ran the script. If you tried
    the update more than once, use the files from the first try since the app last ran
    properly: later ones may describe the release that failed. If you have rolled back before,
    that means the first try after that rollback. Files from before it are too old, and would
    lose everything added since.

4. **Set the release and the backup to go back to.** Put the two real file names in the first
   two lines before pasting this.

    ```sh
    notes=backups/pre-update-YYYYMMDDTHHMMSSZ.txt
    dump=backups/portfolio-YYYYMMDDTHHMMSSZ.dump
    previous_release=$(sed -n 1p "$notes")
    previous_revision=$(sed -n 2p "$notes")
    echo "release: $previous_release, database: $previous_revision"
    ls "$dump"
    ```

    You should see a code after each name, then the name of the backup. If a code is blank or the
    backup is not found, correct the file names and paste it again. The script's notes name their
    backup on the line `backup: wrote`. The backup for a `.release.txt` file has the same time in
    its name.

5. **Check whether you use the dashboard.**

    ```sh
    web_enabled=false
    if [ -n "$(docker compose ps --all --quiet web)" ]; then web_enabled=true; fi
    echo "web_enabled=$web_enabled"
    ```

    You should see `web_enabled=true` if you use the dashboard, and `web_enabled=false` if not.
    If it is wrong, type the right one, such as `web_enabled=true`.

6. **Look for a saved copy of your schedule.** Step 7 uses one if it is there.

    ```sh
    cmp schedules.toml ~/schedules.toml.private
    ```

    You should see nothing, or `No such file or directory`. If it says the files differ, **do not
    go on until you have looked at both and chosen one,** because step 7 uses the saved copy. If
    `schedules.toml` has your settings and the saved copy is out of date, delete that copy with
    `rm ~/schedules.toml.private`. If you lost the terminal during step 7, the saved copy is the
    right one: leave it.

7. **Go back to the old release, keeping your schedule.** The first two lines keep a second copy
   of the schedule as it was before this step, with the date and time in its name. Running the
   step again makes another copy and leaves the earlier ones alone.

    ```sh
    kept=~/schedules.toml.before-rollback-$(date -u +%Y%m%dT%H%M%SZ)
    test -e "$kept" || (umask 077; cp schedules.toml "$kept")
    test -s ~/schedules.toml.private || (umask 077; cp schedules.toml ~/schedules.toml.private)
    test -s ~/schedules.toml.private && git restore schedules.toml && git checkout "$previous_release" && echo "old release ready"
    test -s ~/schedules.toml.private && cp ~/schedules.toml.private schedules.toml && chmod 0644 schedules.toml
    ```

    You should see `old release ready`. Git also says `detached HEAD`, which is expected, and may
    list `schedules.toml`. **If you do not see `old release ready`, stop.** You are still on the
    new release, with your schedule in place. Fix what the error describes, then run this step
    again. If the schedule could not be copied, git changes nothing.

8. **Build the old release.**

    ```sh
    set -- migrate scheduler
    if [ "$web_enabled" = true ]; then set -- "$@" web; fi
    docker compose build "$@" && echo "build finished"
    ```

    You should see `build finished`.

9. **Start the database as the old release had it, and see whether it was changed.**

    ```sh
    docker compose up -d --no-deps --wait db && echo "database ready"
    echo "before the update: $previous_revision"
    echo "now: $(docker compose exec -T db psql -U portfolio -d portfolio -Atc \
      'SELECT version_num FROM alembic_version' </dev/null)"
    ```

    You should see `database ready`, then two codes. **If they are the same,** the database was
    not changed: go straight to step 13. **If they differ,** go on to step 10. If there is no code
    after `now:`, stop and read the error, unless you have already done step 11: then the
    database is empty, so go on to step 10.

10. **Check that the whole backup can be read,** before anything is deleted. Do not use
    `pg_restore --list` for this: it reads only the start, so it accepts a file that was cut short.

    ```sh
    docker compose exec -T db pg_restore -f /dev/null < "$dump" && echo "backup can be read"
    ```

    You should see `backup can be read`. **If you do not, stop. Do not do step 11.**

11. **Empty the database.** This deletes everything in it, so that step 12 can put the backup
    back. `pg_restore --clean` is not enough, because newer tables that are missing from the
    backup can block it.

    ```sh
    docker compose exec -T db psql -U portfolio -d portfolio -v ON_ERROR_STOP=1 --single-transaction <<'SQL'
    DROP SCHEMA public CASCADE;
    CREATE SCHEMA public AUTHORIZATION portfolio;
    REVOKE ALL ON SCHEMA public FROM PUBLIC;
    GRANT ALL ON SCHEMA public TO portfolio;
    SQL
    ```

    You should see `DROP SCHEMA`, `CREATE SCHEMA`, `REVOKE` and `GRANT`, perhaps after a notice.
    The database is now empty: do not start any other service until step 13 ends with `OK`.

12. **Put the backup back.**

    ```sh
    docker compose exec -T db pg_restore -U portfolio --single-transaction \
      -d portfolio < "$dump" && echo "backup restored"
    ```

    You should see `backup restored`. If it says `already exists`, the backup is already back: go
    to step 13. After any other error the database is still empty, because a failed restore leaves
    nothing behind. Fix the cause and run this step again.

13. **Check the database with the old release.**

    ```sh
    docker compose run --rm migrate health
    ```

    You should see a last line starting with `OK: portfolio-digest`. **If you do not, stop. Do
    not do step 14.** Ignore its advice to run `migrate`, and go back to step 9. If it fails again
    with the same message, the notes from step 3 are from the wrong try: do steps 3, 4, 7, 8 and 9
    again with the right ones, then go where step 9 says.

14. **Start everything, only if step 13 ended with `OK`.**

    ```sh
    set -- db backup scheduler
    if [ "$web_enabled" = true ]; then set -- "$@" web; fi
    docker compose up -d --no-deps "$@" && echo "started"
    ```

    You should see `started`. After a minute, `docker compose ps` should say `healthy` beside
    `db`, `backup`, `scheduler` and, if you use it, `web`. If the old release is from before
    [separate networks](#container-networks), all the services share one network again.

15. **Finish off.** Delete every saved schedule once `schedules.toml` is how you want it, and start
    the Akahu timer again if you stopped it in step 1. If your settings are missing from
    `schedules.toml`, look in the copies from step 7 before you delete them:
    `ls ~/schedules.toml.before-rollback-*` lists them, oldest first.

    ```sh
    rm ~/schedules.toml.private ~/schedules.toml.before-rollback-*
    systemctl --user start portfolio-digest-akahu.timer    # only if you use it
    ```

    You should see nothing. The server is back on the old release. To update it later, follow
    the next section.

### Updating again after a rollback

After a rollback the server is on the old release and not on `main`, so `scripts/server-update.sh`
is missing or stops without doing anything, and step 2 of the
[first update](#first-update-to-separate-networks) shows a blank where it should say `main`. Wait
until the cause of the failure is fixed on `main`. Then open a terminal, run
`cd ~/portfolio-digest` and, whether or not the server already has separate networks, do steps 3
to 10 of the first update by hand. Do them before anything below, so that step 6 records the old
release, which is the one to come back to if this update fails too. Stay in the same terminal,
then:

1. **Go back to `main`, keeping your schedule.**

    ```sh
    if cmp schedules.toml ~/schedules.toml.private; then
      git restore schedules.toml && git checkout main && echo "back on main"
      cp ~/schedules.toml.private schedules.toml && chmod 0644 schedules.toml
    fi
    ```

    You should see `back on main`. **If you do not, stop.** Your schedule is in place. Fix what git
    describes, then run this step again. If you lost the terminal during this step, the saved
    copy is the right one: run `cp ~/schedules.toml.private schedules.toml`, then this step again.

2. **Carry on at step 11 of the first update,** and do the rest of its steps. Skip step 20 if
   `docker network ls` does not list `portfolio-digest_default`.

From then on, use the steps in [Updating](#updating) again.

## Backups

The `backup` service dumps the database when it starts and every 24 hours after that, into
`BACKUP_DIR` (default `./backups`). The files belong to `BACKUP_UID:BACKUP_GID` and only
that user can read them.

Dumps older than `BACKUP_KEEP_DAYS` (default 14) are deleted, but only straight after a
new dump succeeds. If backups start failing, the old ones stay until it is fixed, and the
service tries again every 5 minutes. Docker's health check only marks the container
unhealthy. It does not send a message.

To hear about a failure without signing in to the server, set `BACKUP_PUSH_URL` in `.env`
to a Uptime Kuma push URL and create a Push monitor with a 26-hour heartbeat. The URL is
a secret. After each dump is written, the service pings it with a short timeout and logs
only "monitoring ping sent" or "monitoring ping failed". It never prints the URL, and it
does not ping when the dump fails, so a missed heartbeat means dumps have stopped. A failed
ping does not by itself fail the dump.

```sh
docker compose ps backup        # "healthy" means a dump was written in the last 26 hours
docker compose logs backup      # one line per dump, and the reason for any failure
```

### Encrypted off-site copies

Copy dumps and their release metadata to a separate location off the server. Encrypt them
before transfer, for example with `age` or `gpg`. Keep the decryption key separately from
both the server and the backup destination, with a recoverable private copy. For example,
using an invented recipient placeholder:

```sh
age -r '<backup recipient public key>' -o portfolio.dump.age backups/portfolio-YYYYMMDDTHHMMSSZ.dump
```

Transfer the encrypted file and encrypted metadata through your normal secure copy
process. Never put passwords or private keys in commands or git. Periodically retrieve,
decrypt and test a copy using the scratch procedure below, including access to the
separately stored key. Retention on the server is not off-site retention.

### Test a restore

Use a disposable database whose name contains `restoretest`. This does not touch the
production database. The administrator creates it for the unprivileged `portfolio` role:

```sh
docker compose exec -T db psql -U postgres -d postgres -v ON_ERROR_STOP=1 <<'SQL'
CREATE DATABASE portfolio_restoretest OWNER portfolio;
REVOKE ALL ON DATABASE portfolio_restoretest FROM PUBLIC;
SQL
docker compose exec -T db pg_restore -U portfolio --clean --if-exists --single-transaction \
  -d portfolio_restoretest < backups/portfolio-YYYYMMDDTHHMMSSZ.dump
docker compose exec -T db psql -U portfolio -d portfolio_restoretest -Atc \
  'SELECT version_num FROM alembic_version'
```

Select the release recorded with the dump and verify that its Alembic head matches the
restored revision. If metadata is missing, use the isolated restore's `alembic_version`
and release history to identify a compatible release; never infer it from the filename.
Use a separate maintenance window for checking out that release, with scheduler, web,
backup and any Akahu timer stopped. First note where the server is now, and set the release
to test:

```sh
original=$(git branch --show-current)
original=${original:-$(git rev-parse HEAD)}
previous_release=<matching-release-commit>
echo "to get back: $original"
```

You should see `main`, or a long code if the server was rolled back. Write it down. Then do
steps 6 and 7 of the [rollback](#failed-migration-rollback), which keep your private schedule.
**Go on only if you see `old release ready`.** Here and below, where the rollback's steps 7, 8 and
15 say "old release", they mean the release being checked out.

If you lose the terminal before `old release ready`, run `cd ~/portfolio-digest` in a new one and
type only the `previous_release=` line again, not the whole block: the block would note the
release being tested as the place to go back to. Then do steps 6 and 7 again.

Rebuild `migrate`, then run health against only the scratch database. This override reuses the
private container credentials without putting a password in arguments or output:

```sh
docker compose build migrate
docker compose up -d --no-deps --wait db         # on that release's network
docker compose run --rm --entrypoint python migrate -c '
import os
from sqlalchemy.engine import make_url
from portfolio_digest.cli import main
url = make_url(os.environ["DATABASE_URL"]).set(database="portfolio_restoretest")
os.environ["DATABASE_URL"] = url.render_as_string(hide_password=False)
raise SystemExit(main(["health"]))
'
docker compose exec -T db psql -U postgres -d postgres -v ON_ERROR_STOP=1 \
  -c 'DROP DATABASE portfolio_restoretest'
```

Do not migrate the scratch database before health: that would conceal a release mismatch.
If any step fails, inspect it and remove the scratch database once finished.

Then go back to where the server was. If you lost the terminal, first run
`cd ~/portfolio-digest`, and type `original=` followed by what you wrote down:

```sh
test -e ~/schedules.toml.private && git restore schedules.toml && git checkout "$original" && echo "back where it was"
test -e ~/schedules.toml.private && cp ~/schedules.toml.private schedules.toml && chmod 0644 schedules.toml
```

If this prints nothing at all, there is no saved copy. The `schedules.toml` in the folder is then
the only one, so leave it alone and do not run `git restore` by hand. This happens if you have
already finished step 15, when nothing is left to do, or if you skipped steps 6 and 7, when the
server never moved: carry on with the steps below.

Otherwise, **go on only if you see `back where it was`.** If you are about to restore a backup, go
to [Restoring](#restoring) now. If not, do steps 5, 8, 9 and 13 to 15 of the rollback, which
rebuild, check and start the release now checked out. In step 9 you only need `database ready`:
ignore the codes, and go to step 13. Leave production writers stopped until step 13 ends with `OK`.

## Restoring

This puts a backup back outside an update, for example after losing data. You need a backup and
the release that matches it. If the backup has no notes beside it, first use
[Test a restore](#test-a-restore) to identify that release.

Follow [Failed-migration rollback](#failed-migration-rollback) from step 1 to step 15, with these
differences:

- **Step 3:** choose the backup you want, and the notes saved with it if there are any.
- **Step 4:** if there are no notes, paste this instead, with the real file name and release:

    ```sh
    dump=backups/portfolio-YYYYMMDDTHHMMSSZ.dump
    previous_release=<matching-release-commit>
    git log -1 --oneline "$previous_release" && ls "$dump"
    ```

    You should see the release, then the name of the backup.
- **Step 9:** you should see `database ready`. Ignore the rest, and always go on to step 10.

Do not migrate the restored database forward by hand. Afterwards the server is on the backup's
release and not on `main`, so use
[Updating again after a rollback](#updating-again-after-a-rollback) for the next update.

The backup is restored as `portfolio`, which owns its objects, so it cannot run with superuser
rights.

On a new server, follow [First install](#first-install) only through creating `.env`
and the backup folder. Copy the private schedule and dump securely. Set the dashboard
password only if needed. Leave `DASHBOARD_BIND=127.0.0.1` until Tailscale is running on the new
server: with an address the server does not have yet, `web` fails and `backup` never starts.
Then do steps 3 to 15 with the differences above. In step 5, type `web_enabled=true` if you use
the dashboard, because there is no container to find yet. If you use the Akahu timer,
[install it](AKAHU.md#nightly-run-and-monitoring) after step 14, because step 15 can only start a
timer that is installed. Do not create a new schema with `migrate` before or after restoring.
Leave services stopped if the restore or the health check fails.

## Notes

- The database passwords only take effect when the `pgdata` volume is first created.
  Changing them later in `.env` needs an `ALTER ROLE` inside the database as well.
- The app and the backups log in as the `portfolio` role, which owns its own database but
  is not a superuser and cannot connect to any other database. The `postgres` superuser
  password is only given to the database container.

## Container networks

Each service joins only the networks it needs, so a break-in to one container reaches less:

| Service | Database | Internet | Published port |
| --- | --- | --- | --- |
| `db` | itself | no | none |
| `web` | yes | no working connection | the dashboard |
| `migrate`, `scheduler` | yes | yes: prices, Akahu, Gmail, mail, monitoring pings | none |
| `backup` | yes | yes: its optional monitoring ping | none |

`db` is on an internal Docker network, which has no route out. An internal network cannot
publish a port, so `web` also joins the `dashboard` network, where Docker's outbound address
translation is off. Replies from the internet cannot find their way back to `web`, so it
cannot hold a connection open.

What this does not do:

- **It is not a firewall for `web`.** Packets can still leave the server unanswered, and
  Docker still forwards its DNS lookups, so a determined attacker could leak small amounts of
  data. A proxy container in front of `web` would be the way to block it completely.
- **It does not protect the server from its own containers.** A container can still connect
  to services listening on all of the server's addresses, such as SSH.

Docker Engine 28.0.0 or later is needed. Older versions let other machines on your home
network reach a port published to `127.0.0.1`, and those before 25.0.5 also forward DNS
lookups from an internal network. Check with `docker version`.

After any change here, or to Docker itself, check the running server:

```sh
scripts/check-compose-networks.sh                # every line should start with "ok"
```

If `docker network ls` shows `portfolio-digest_default`, the server was set up when every
container shared one network, and these limits are not in place yet. Do
[First update to separate networks](#first-update-to-separate-networks).

## Dashboard upgrade note

Existing servers can keep deploying, migrating, scheduling and backing up without
setting `DASHBOARD_PASSWORD`. Compose defaults it to an empty value. Before starting
the optional dashboard, set a random password of at least 16 characters in the
server's private `.env`. The dashboard refuses to start with a missing or shorter
password.

If your existing dashboard uses Tailscale Serve, set `DASHBOARD_HOSTNAMES` in the
server's private `.env` to its dashboard hostname before redeploying `web`, for
example `DASHBOARD_HOSTNAMES=dashboard.example.ts.net` (a placeholder, without a
scheme or port). Otherwise, the Host allow-list rejects requests with HTTP 400.

## Private dashboard over Tailscale

The `web` service shares the app package and database. It runs FastAPI on container port
8000 with one worker. `GET /healthz` requires sign-in and returns `ok` without reading the
database. Compose checks its anonymous 303 sign-in redirect for liveness. Only its
host binding is published; the database remains private.
The default is `127.0.0.1:8000`. Never publish it on a wildcard or public address, configure
router forwarding, or use Tailscale Funnel.

1. Install Tailscale on the server and the devices you use to view the dashboard. Restrict
   access to trusted devices using your tailnet's access policy. Every page also requires
   the dashboard password before showing financial data, including import notes.
2. Set `DASHBOARD_BIND` in the server's private `.env` to the IP printed by `tailscale ip -4`
   (normally `100.x.y.z`). Set `DASHBOARD_PASSWORD` to a long random value, at least 16
   characters, for example generated by `openssl rand -hex 32`. Keep it only in `.env`.
3. From the server checkout, run `scripts/deploy-dashboard.sh`. It validates the host IP,
   takes a backup, builds and starts the web service after migrations. The same script is
   declared as the manual `dashboard` deploy action in `.sekreton/config.toml`; it requires
   Docker, the server's existing private `.env` and backup directory on the execution host.
   For remote server deployment, see the optional `server` action below.
4. Visit `http://<server-tailscale-ip>:8000` on a trusted tailnet device. Adjust
   `DASHBOARD_PORT` if needed. Loopback, Tailscale IPv4 and Tailscale IPv6 are accepted by
   the app guard. For IPv6, use a Compose override with Docker's bracketed IPv6 binding
   syntax; `DASHBOARD_BIND` itself must remain the bare address.

For HTTPS, keep `DASHBOARD_BIND=127.0.0.1`, use
`tailscale serve --bg http://127.0.0.1:8000`, and set `DASHBOARD_SECURE_COOKIE=true` before
restarting web. Set `DASHBOARD_HOSTNAMES` to the hostname in the tailnet HTTPS URL
printed by Tailscale Serve, without a scheme or port. It accepts comma-separated
hostnames. The Host allow-list also accepts `DASHBOARD_BIND`, `127.0.0.1` and
`localhost`, with or without a port. For direct tailnet
HTTP leave `DASHBOARD_SECURE_COOKIE=false`; the transport is encrypted by Tailscale.
No reverse proxy trust is enabled, and no external CDNs, fonts or analytics are loaded.

Every page requires sign-in except the sign-in form and static assets. Sign-out is a
CSRF-protected POST. Anonymous GETs redirect to sign-in and return to the requested
local path and query after successful sign-in. The sign-in page shows no portfolio data.
Every POST checks a CSRF token, including sign-in and sign-out. Sessions are server-side,
expire eight hours after sign-in or after 30 minutes without activity, and use HttpOnly,
SameSite=Strict cookies. HTTPS uses the `__Host-portfolio_session` cookie name;
`DASHBOARD_SECURE_COOKIE` accepts boolean values such as `true`, `1` and `yes`.
Opening the sign-in form creates a CSRF session lasting ten minutes. Anonymous sessions
have a separate 1,024-session cap and evict the oldest anonymous session when full;
they never evict signed-in sessions. Signed-in sessions have their own 1,024-session cap.
Five failed sign-ins in five minutes block that client address for the remainder of
that window. Behind Tailscale Serve or a shared Docker proxy, the per-address limit
can act globally because clients share the apparent address. Forwarded headers are
not trusted. A global ceiling of 50 failures in five minutes also limits attempts
across all clients. Restarting web revokes sessions and resets these limits.
Do not run multiple workers or replicas.
Rotate the password by editing `.env` and recreating web and scheduler, which both hold it:
see [INCIDENT.md](INCIDENT.md#database-and-dashboard). Access logs are disabled and
password fields are never returned in error responses.

Use the CLI import commands in [IMPORTING.md](IMPORTING.md) for broker files. The dashboard
shows import status, row counts and notices and uses the same undo and reconciliation
services. Paste a complete CSV snapshot into reconciliation; results are calculated on
request and are not retained. Corrections add signed adjustment records, preserving the
original imported records and their audit trail.

### Valuation and returns integration

The dashboard loads the same stored inputs as the CLI returns report and uses the #4
returns engine for opening and closing values, capital gain, gross dividends, currency
gain, total return and percentages, including market and portfolio totals. Periods use
the engine's opening-close boundaries (see [RETURNS.md](RETURNS.md)). Missing inputs
make the selected period's figures unavailable with an explanation; carried-forward
observations use the engine's trading-calendar flags. All calculations use Decimal.
The value chart samples at most 180 closing valuations calculated by the same engine.
Values exclude cash; changes in value include trades and are not investment returns.

## Optional Sekreton deployment action

After first install, the manual `server` action in `.sekreton/config.toml` runs
`scripts/deploy.sh`, which signs in to the server over SSH and asks for an update. It never
runs by itself on merge. The update is `scripts/server-update.sh`, which is already on the
server. The deploy key is tied to that one script, so a stolen key cannot open a shell, copy
files or read `.env`.

**This action cannot be used yet.** The server can only be reached over Tailscale, and there is
no supported way for a Sekreton action to join your Tailscale network. **Do not forward SSH from
the internet to make it work,** on your router or with Tailscale Funnel: that would open the
server's sign-in to everyone. Until there is a supported way, update by hand with the steps in
[Updating](#updating), and leave the setup below.

**If you used this action before, remove the old key now.** It can still open a full shell.
Delete its line from `~/.ssh/authorized_keys` in the account it signed in to, and delete the
`DEPLOY_SSH_KEY` and `DEPLOY_CHECKOUT` secrets under Settings → Deploy & Publish.

The script takes a backup and records recovery metadata, preserves the server's schedule
configuration, then fast-forwards `main`. It builds the app and optional web, stops scheduler
and web before migrating, checks database health, then starts the services including web when
enabled. Migration or health failure leaves scheduler and web stopped for investigation. It takes
a lock, so it cannot start while another run of it is going. Commands typed by hand do not take
that lock, so use the script for updates by hand too. Mail and database credentials stay in the
server's `.env`; the action does not receive them.

The setup below is for when the action can be used. It is done once, by hand, on the server.
Bring the server up to date with [Updating](#updating) first, so that
`scripts/server-update.sh` is there. Disable the old systemd price timer as described above.

### 1. Create the deploy user

Use an account that does nothing else. It has no password and no sudo. **It does have Docker
access, and that is as powerful as root**, which is why its key must be limited in steps 2
and 3. It has to own the checkout, `.env`, the backup folder and the Akahu timer.

```sh
# As your own user. Replace <deploy-user> with the name you choose.
sudo adduser --disabled-password --gecos "" <deploy-user>
sudo usermod -aG docker <deploy-user>
sudo loginctl enable-linger <deploy-user>        # keeps its Akahu timer running

# Stop everything using the old location, then move it.
systemctl --user disable --now portfolio-digest-akahu.timer    # only if installed
cd ~/portfolio-digest
docker compose stop
cd ~
sudo mv ~/portfolio-digest /home/<deploy-user>/portfolio-digest
sudo chown -R <deploy-user>: /home/<deploy-user>/portfolio-digest
```

If `BACKUP_DIR` is outside the checkout, change its owner in the same way. Then start the
services again as the new user:

```sh
sudo -iu <deploy-user>
cd ~/portfolio-digest
git remote get-url origin                        # must be the https:// address
nano .env                                        # BACKUP_UID and BACKUP_GID: see below
docker compose up -d db backup scheduler         # add web if you use the dashboard
```

Set `BACKUP_UID` and `BACKUP_GID` to what `id -u` and `id -g` print for the new user. If you
use the Akahu timer, first let this user's sessions manage it, then install it again from
[Akahu setup](AKAHU.md#nightly-run-and-monitoring):

```sh
echo 'export XDG_RUNTIME_DIR=/run/user/$(id -u)' >> ~/.profile
. ~/.profile
```

From now on, run the commands in this guide as this user, starting with
`sudo -iu <deploy-user>` from your own account.

### 2. Limit the key

On your own computer, make a key used for nothing else:

```sh
ssh-keygen -t ed25519 -N "" -C portfolio-digest-deploy -f portfolio-digest-deploy
```

On the server, as the deploy user, add its public half to `~/.ssh/authorized_keys` as one
line. The folder needs mode `700` and the file `600`:

```text
restrict,command="/home/<deploy-user>/portfolio-digest/scripts/server-update.sh" ssh-ed25519 <public key>
```

`command=` runs the update whatever the caller asks for. `restrict` turns off terminals and
every kind of forwarding.

### 3. Limit the user

This repeats the limits in the SSH server's own settings, so that a key added to
`authorized_keys` later is held to them too. As your own user, create
`/etc/ssh/sshd_config.d/portfolio-digest-deploy.conf`:

```text
Match User <deploy-user>
    ForceCommand /home/<deploy-user>/portfolio-digest/scripts/server-update.sh
    AuthenticationMethods publickey
    PasswordAuthentication no
    PermitTTY no
    AllowTcpForwarding no
    DisableForwarding yes
```

Keep your current session open while you check and load it:

```sh
sudo sshd -t && sudo systemctl reload ssh
# Must print the forced command. If it prints "none", sshd is not reading that folder.
sudo sshd -T -C user=<deploy-user>,host=any,addr=127.0.0.1 | grep forcecommand
```

If you use Tailscale SSH (`tailscale up --ssh`), it answers SSH over Tailscale itself and
ignores both of these files. Turn it off, or make sure your tailnet policy lets nobody sign in
as the deploy user.

### 4. Give Sekreton the key

Under Settings → Deploy & Publish, set these four secrets, then delete the private key file
from your computer:

- `DEPLOY_HOST`: the server's private address. There is no supported way for Sekreton to reach
  it yet, as the start of this section says. Never forward SSH from the internet to it.
- `DEPLOY_USER`: the deploy user's name.
- `DEPLOY_SSH_KEY`: the whole private key file.
- `DEPLOY_KNOWN_HOSTS`: the address, a space, then the contents of
  `/etc/ssh/ssh_host_ed25519_key.pub` read on the server itself.

Run the `server` action once. If it fails with `portfolio-digest-update: command not found`,
the key is not limited: go back to step 2.

Whoever steals this key can still start updates, each with a backup and a short restart, or
cut one off part-way and leave the app stopped. They can also fill the disk with backups, because
backups are deleted only by age (`BACKUP_KEEP_DAYS`), however many there are. Deleting the key's
line from `authorized_keys` stops all of this. See [INCIDENT.md](INCIDENT.md).

### Price and movement alerts

Apply the database migration before starting the updated scheduler:

```bash
docker compose run --rm migrate migrate
docker compose up -d --build scheduler
docker compose run --rm migrate alerts check --dry-run
```

The existing scheduler checks alerts immediately after every scheduled price fetch,
including partial fetches. Manual `prices fetch` does not send alerts. Use
`alerts check` for an explicit check. No additional timer or scheduler is needed.
The dry-run prints alerts currently due, and any rules skipped because units or a valuation
could not be checked. It neither sends notifications nor changes suppression state.
Its terminal output contains portfolio figures, so keep it private. Skipped rules are also
written to the log, with the rule name and the reason, and without prices or values.

Set these rules in the server's `schedules.toml`, then restart the scheduler:

```toml
[alerts]
enabled = true
daily_percent = "10"
portfolio_drop_percent = "5"
period_days = 7
stale_trading_days = 3
# Optional. Repeats portfolio-drop and stale rules while they stay triggered.
# Daily moves send once per pair of close dates and do not use this interval.
# cooldown_hours = 24

[alerts.holdings."NZX:EXAMPLE"]
daily_percent = "15"
# Other holding thresholds inherit the global values.
```

Threshold comparisons are strict: exactly 10% does not exceed a 10% rule. Daily
movement compares fresh closes on adjacent completed trading days in the holding's
listing currency, adjusted for splits. Fees, trades and currency movements do not
change this price comparison. The delivery row records the pair of close dates that
triggered it. That pair sends once: a second fetch the same day, or a weekend check
of Friday's closes, does not send again. A later qualifying pair sends even when the
earlier move never fell back under the threshold. Missing closes leave its
suppression state unchanged. A daily row recorded before close dates were stored has
no pair, so the next check can send the current move once and then records the dates.
Staleness counts completed exchange trading days, excluding weekends and exchange
holidays. If no fresh price exists, it counts from the first trade. Sold holdings do
not trigger holding alerts.

Portfolio value uses the shared returns engine's opening and closing valuations in
the portfolio's base currency across the configured calendar-day period. The period
ends on the most recent date completed by all portfolio markets and, when needed,
the FX market, so a close that is not yet due does not suppress the check. This is a
value-drop rule: sales and withdrawals can reduce it, purchases can offset falls,
and it is not a cash-flow-adjusted performance percentage. Incomplete or stale
valuations suppress that evaluation rather than inventing figures. A skipped rule is
logged and, on `alerts check --dry-run`, printed with the rule name and the reason.

Emails list the triggering figures and a reminder to open the private dashboard over
Tailscale. They reuse `MAILER`, sender and `recipients` (or `MAIL_OWNER` when empty).
Delivery state lives in the database and survives scheduler restarts. Each portfolio is
locked, evaluated and committed separately. Successful sends and rule clears commit
before moving to the next portfolio, so a later failure cannot roll them back.
Scheduled checks also checkpoint each completed portfolio in the scheduler JSON file
and skip it on retries of that occurrence. Dry runs neither commit nor checkpoint.
Each portfolio-drop and stale rule sends once until a successful evaluation clears
it. Optional `cooldown_hours` repeats those rules while they remain triggered. A
daily move ignores that cooldown and sends again only for a new pair of close dates.
Clearing a daily move, because it no longer exceeds the threshold or the holding is
sold, removes the recorded pair so a later qualifying pair can send.
Failed email delivery is retried without recording a sent alert; other portfolios
continue before the overall failure is reported. A process failure after email delivery but before the database
commit can cause a duplicate on retry, since email and the database cannot commit
atomically.

Push is off by default. In the server's private `.env`, set `ALERT_NTFY_URL` to an HTTPS
topic URL and optionally `ALERT_NTFY_TOKEN`, or set both `ALERT_PUSHOVER_TOKEN` and
`ALERT_PUSHOVER_USER`. ntfy takes precedence if both providers are configured. Recreate
the scheduler container after changing environment values. By default
(`ALERT_PUSH_DETAIL=minimal`) a push says only how many new alerts there are and points
to your email or the dashboard, so no portfolio names, holdings or figures reach the push
provider. Set `ALERT_PUSH_DETAIL=full` to push the same text as the email instead; then use
only a private topic or account. Never put
private URLs or tokens in TOML, commands or git. Legacy report monitoring in TOML
is supported only for migration; move it to `REPORT_KUMA_PUSH_URL` in `.env`. Push requests
refuse redirects to protect tokens and portfolio figures.
Push failures emit a generic warning without
secrets and do not retry an already successful email.
