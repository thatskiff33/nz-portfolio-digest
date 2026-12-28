# If a key is stolen or the server is broken into

Use this page when a secret may have leaked, or someone may have been on the server.
Fixing the way in is not enough: whoever got in may have copied every key, and can come back
with them until each one is replaced.

- **One secret leaked, and nobody was on the server:** find its row in
  [the table](#3-replace-every-secret), revoke it, replace it and recreate the services
  listed. You can skip the rest.
- **Someone may have been on the server, or a suspect release was deployed:** work through
  all five steps in order. Assume they read everything in `.env` and every backup.
- **The GitHub repo or the agents were hijacked:** start with
  [SECURITY.md](../SECURITY.md#if-the-pipeline-is-compromised), which sends you here if the
  server is affected.

Some of what you need cannot be on the server, so write down privately, before you need it,
where you keep the backup decryption key and how you sign in to the Tailscale admin console.

In the commands, replace anything in `<angle brackets>`. If you have set up the
[deploy user](DEPLOY.md#optional-sekreton-deployment-action), run the `docker` and
`systemctl --user` commands as that user and the `sudo` commands as your own.

## 1. Cut the server off

1. **Connect a keyboard and screen to the server and sign in there**, with your account's
   password. Do not go on until that works. SSH over Tailscale stops at the next step, and SSH
   from your home network stops once the server is unplugged. Leave both connected until step 5
   says you can take them away.
2. **Remove it from Tailscale.** In the [admin console](https://login.tailscale.com/admin/machines),
   open Machines, then the server's menu, and choose Remove. This revokes its node key, so a
   copy of the key is useless too.
3. **Unplug its network cable, or turn off its Wi-Fi, if someone may still be in.** Leaving
   Tailscale does not stop the server reaching the internet, or your home network reaching it.
4. **Stop the app**, and first the nightly Akahu timer, which would start the database again.
   Use `stop`, not `down`: `down` deletes the containers and their logs. Stopping does clear
   each app container's `/tmp`, which is held in memory, so anything left there is lost. Cutting
   the server off matters more.

   ```sh
   systemctl --user disable --now portfolio-digest-akahu.timer    # only if installed
   cd ~/portfolio-digest
   docker compose stop
   ```

Do not run any deploy or update until you reach step 5.

## 2. Save the evidence

Do this before changing anything else on the server. Recreating a container deletes its logs.
Copied keys keep working while you do it, so if someone can help, have them start revoking at
the providers ([step 3](#3-replace-every-secret)) from another computer, mail accounts first.

```sh
(
  umask 077
  mkdir -p ~/incident
  cd ~/portfolio-digest
  docker compose logs --timestamps --no-color > ~/incident/compose.log
  docker ps -a --no-trunc > ~/incident/containers.txt
  docker images --digests > ~/incident/images.txt
  git log -5 > ~/incident/release.txt
  git status --ignored >> ~/incident/release.txt
  systemctl --user list-timers --all > ~/incident/user-timers.txt
)
```

Then the system's own logs, and everything that lets someone sign in or runs by itself, as a
user with sudo. Step 3 changes some of these files, so this is the only record of how they were:

```sh
(
  umask 077
  mkdir -p ~/incident
  sudo journalctl --since "60 days ago" > ~/incident/journal.log
  sudo journalctl -t sshd -t sshd-session > ~/incident/ssh.log
  sudo cat /var/log/auth.log > ~/incident/auth.log # older systems only
  sudo systemctl list-timers --all > ~/incident/system-timers.txt
  # authorized_keys files, the SSH server's settings, cron jobs and systemd timers.
  sudo sh -c '
    find / \( -path /proc -o -path /sys \) -prune -o -name "authorized_keys*" -print0 |
      tar -czf - --exclude="*ssh_host_*_key*" --null -T - \
        /etc/ssh /etc/crontab /etc/cron.* /var/spool/cron /etc/systemd \
        /root/.config/systemd /home/*/.config/systemd /var/lib/systemd/linger
  ' > ~/incident/access.tar.gz
  tar -tzf ~/incident/access.tar.gz | grep -e authorized_keys -e sshd_config
)
```

`Cannot stat` only means that this server does not have that file or folder. The last command
must list your `authorized_keys` and `etc/ssh/sshd_config`. If it does not, do not start step 3.
The server's own SSH host keys are left out on purpose, and so are copies with `ssh_host_` in
the name, such as `old_ssh_host_rsa_key`.

Copy both `incident` folders to a USB stick or another computer, then keep them private: they
can hold personal details. Never attach them to a GitHub issue.

## 3. Replace every secret

Work from another computer you trust. Revoke each old secret as soon as the provider lets
you, because that is what locks the attacker out.

**If you are working through all five steps, do not put any replacement on the server yet.**
Anything left behind on it could read the new `.env`. Keep the replacements in your password
manager until step 5, after you have searched or reinstalled the server. The one exception is
[your own SSH key](#changing-your-own-ssh-key), whose public half is not a secret.

Use only the rows for services you have set up. If you are replacing one secret by itself, put
the replacement in `.env` and recreate the services in the last column:

```sh
docker compose up -d --no-deps --force-recreate <services>
```

`docker compose restart` is not enough: it keeps the old values from `.env`. The `migrate`
service, which also runs the Akahu sync, reads `.env` afresh every time, so it is never listed.

### Database and dashboard

| Secret | Revoke the old one | Replace it | Recreate |
| --- | --- | --- | --- |
| `POSTGRES_ADMIN_PASSWORD` | Changing it in the database revokes it: see [below](#changing-the-database-passwords) | `openssl rand -hex 32`, then the same value in `.env` | `db` |
| `APP_DB_PASSWORD` | As above | As above | `db`, `backup`, `scheduler`, `web` |
| `DASHBOARD_PASSWORD` | Recreating `web` revokes it, and signs out every dashboard session | `openssl rand -hex 32` into `.env` | `web`, `scheduler` |

### Akahu and Gmail import

| Secret | Revoke the old one | Replace it | Recreate |
| --- | --- | --- | --- |
| `AKAHU_USER_TOKEN` | [My Akahu](https://my.akahu.nz), Developers, Danger Zone: regenerate the user access token. The old one stops at once | Copy the new token into `.env` | `scheduler` |
| `AKAHU_APP_TOKEN` | Same place: delete the Personal App. This ends all its access | Create a new app and reconnect your provider: see [Akahu setup](AKAHU.md#personal-app-setup). Check `AKAHU_ACCOUNT_IDS` still matches | `scheduler` |
| `GMAIL_REFRESH_TOKEN` | [Google Account connections](https://myaccount.google.com/connections): remove the app's access. The token could read the whole mailbox, not just the one label | Run `portfolio-digest gmail authorise` again, after replacing the client secret: see [the Gmail feed](IMPORTING.md) | `scheduler` |
| `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET` | [Google Cloud console](https://console.cloud.google.com/auth/clients), the OAuth client: disable, then delete, the old secret | Add a new secret to the same client. The client ID is not secret and stays the same | `scheduler` |

### Outgoing mail

| Secret | Revoke the old one | Replace it | Recreate |
| --- | --- | --- | --- |
| `GMAIL_APP_PASSWORD` | [Google app passwords](https://myaccount.google.com/apppasswords): delete it. It could read and send mail for the whole account, so check the account's recent activity, filters and forwarding too | Create a new one: see [Gmail](DEPLOY.md#gmail-default) | `scheduler` |
| `POSTMARK_SERVER_TOKEN` | Postmark, the server's API Tokens tab: delete the old token once a new one exists | Generate a new token there | `scheduler` |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | AWS IAM: delete the access key, then the IAM user it belongs to. Temporary sessions started with the key can outlive it by up to 36 hours, but not the user's permissions | Create a new IAM user that can only send mail (`ses:SendRawEmail`), with a new access key | `scheduler` |
| `AWS_SESSION_TOKEN` | If it came from a role, AWS IAM, that role: revoke active sessions. If it came from an IAM user, delete the user as above | Request new temporary credentials | `scheduler` |
| `SES_SMTP_USERNAME`, `SES_SMTP_PASSWORD` | AWS IAM: the username is an access key ID. Delete that key from its IAM user | Amazon SES, SMTP settings: create new SMTP credentials | `scheduler` |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | Your mail provider: change or delete the password | Create a new one there | `scheduler` |

### Alerts and monitoring

| Secret | Revoke the old one | Replace it | Recreate |
| --- | --- | --- | --- |
| `ALERT_NTFY_URL` | The topic name is the secret, and an open topic cannot be revoked. Stop using it and unsubscribe your devices | Choose a new random topic name and subscribe to it | `scheduler` |
| `ALERT_NTFY_TOKEN` | ntfy, Account, Access tokens: delete it | Create a new one there | `scheduler` |
| `ALERT_PUSHOVER_TOKEN` | [Pushover](https://pushover.net), Your Applications: delete the application | Create a new application | `scheduler` |
| `ALERT_PUSHOVER_USER` | Pushover, Settings: reset the user key | Copy the new key, and update anything else that uses it | `scheduler` |
| `UPTIME_KUMA_PUSH_URL`, `REPORT_KUMA_PUSH_URL`, `REPORT_PRICES_KUMA_PUSH_URL` | Uptime Kuma, edit each Push monitor: Reset Token, then save | Copy the new push URL | `scheduler` |
| `BACKUP_PUSH_URL` | As above | As above | `backup` |
| `kuma_push_url` and `prices_kuma_push_url`, if the server's `schedules.toml` still has them | As above | Move them to `REPORT_KUMA_PUSH_URL` and `REPORT_PRICES_KUMA_PUSH_URL` in `.env`, and delete them from `schedules.toml` | `scheduler` |

With a leaked push URL, someone can hide a failure by reporting that all is well.

### Keys to the server and the backups

| Secret | Revoke the old one | Replace it | Recreate |
| --- | --- | --- | --- |
| `DEPLOY_SSH_KEY` | Delete its line from the deploy user's `~/.ssh/authorized_keys`, and from any other account that has it | Only if you use the [deployment action](DEPLOY.md#optional-sekreton-deployment-action): make a new key and give it to Sekreton, as in [Limit the key](DEPLOY.md#2-limit-the-key) | nothing |
| `DEPLOY_KNOWN_HOSTS` (the server's own SSH host keys) | `sudo rm /etc/ssh/ssh_host_*` | `sudo ssh-keygen -A`, restart SSH, then update the secret in Sekreton. Your own computers then refuse to connect, with `Host key verification failed`: on each one, remove the old entry with `ssh-keygen -R <address>` | nothing |
| Your own SSH keys that can sign in to the server | **Not until the new key works:** see [below](#changing-your-own-ssh-key). Then delete their lines from `authorized_keys` here and on every other machine that trusts them | Make a new key on a computer you trust, then add and test it first | nothing |
| Any private key or token stored on the server, such as one for GitHub | Delete it at the provider | Only if the server really needs it: this app does not | nothing |
| Off-site backup decryption key | It cannot be revoked. Old copies can always be read with the old key, so delete them from the off-site store once new ones exist | Make a new key away from the server, then encrypt fresh copies with it: see [Encrypted off-site copies](DEPLOY.md#encrypted-off-site-copies) | nothing |
| Login for the off-site backup store | The storage provider: delete the key or change the password | Create a new one that can add files but not delete them, if the provider allows it | nothing |
| Tailscale node key | Done in step 1 | Done in step 5 | nothing |

The backup decryption key should never have been on the server. If it was not, it is safe
unless it leaked some other way.

The `.key` file in the `scheduler-state` volume only disguises report recipients' addresses,
which are also in `.env`. Leave it alone: the scheduler will not start without it.

### Changing your own SSH key

Add and test the new key before deleting the old one, or you can lock yourself out. Do this even
if you are working through all five steps: only the public half goes on the server, and that is
not a secret.

1. On a computer you trust, make the key: `ssh-keygen -t ed25519 -f ~/.ssh/<new-key>`.
2. At the server's keyboard, add the contents of `<new-key>.pub` to your own
   `~/.ssh/authorized_keys` as a new line. A USB stick saves typing it. Delete nothing yet.
3. From that computer, test that the new key signs in by itself. `-F none` ignores that computer's
   SSH settings, which could offer the old key instead:

   ```sh
   ssh -F none -o IdentitiesOnly=yes -o PasswordAuthentication=no -i ~/.ssh/<new-key> <you>@<server's home network address>
   ```

   If it warns `Identity file ... not accessible`, it did not use the new key, even if it signs in.
   Correct the file name and test again.
4. Only once that has signed in, delete the old keys' lines.

**If the server is unplugged, you cannot test yet.** Do 1 and 2 now, leave the old lines in place,
and do 3 and 4 as soon as you reconnect it in [step 5](#5-bring-it-back). The old keys are no use
to anyone while it is unplugged.

### Changing the database passwords

Editing `.env` does not change a password that is already in the database. Start only the
database, and set both passwords there first:

```sh
docker compose up -d --no-deps --wait db
docker compose exec db psql -U postgres -d postgres
```

At the `postgres=#` prompt, enter these one at a time. `\password` runs `ALTER ROLE` for you
and asks for the new value without showing it or saving it in a log. `\du` should list only
`postgres` and `portfolio`:

```text
\password postgres
\password portfolio
\du
\q
```

Then put the same two values in `.env`.

### What you cannot undo

A database dump that has been copied stays copied, and changing passwords does not help. It
holds your trades, holdings and account balances. Tell anyone else whose portfolio is in it,
and be wary of calls or emails that quote those details.

## 4. Look for access left behind

**If someone may have had root or Docker access, reinstall the server instead of searching
it.** Docker access is as good as root, and they could have hidden something these checks will
not find.

1. **Copy what you need off the server first, because reinstalling wipes it:** the whole backup
   folder (`backups`, or your `BACKUP_DIR`) with its `.txt` files, `schedules.toml`, your
   settings from `.env`, and the `incident` folders again if you have added to them. Check on
   the other computer that the dumps are there and complete: `sha256sum <file>` must print the
   same code for each dump on both computers (`shasum -a 256` on a Mac).
2. Install a clean system, then follow "On a new server" at the end of
   [Restoring](DEPLOY.md#restoring), with a dump from before the break-in. Use only new secrets,
   and type the settings into a fresh `.env` rather than copying the old file back. Add only your
   new public SSH key.
3. Carry on at step 5, leaving out what the restore has already done.

Otherwise, check each of these. Anything you cannot explain counts as a break-in: save a copy
in the `incident` folder, then reinstall.

**Ways to sign in.** Every key should be one you know, including any old key of your own that
you still have to delete in step 5, and the deploy user's line must still start with
`restrict,command=`. The second command prints the SSH server's settings: look for an
`AuthorizedKeysFile`, `AuthorizedKeysCommand`, `TrustedUserCAKeys` or `Match` line you did not
write, because each can let in a key the first command does not show:

```sh
sudo find / \( -path /proc -o -path /sys \) -prune -o -name 'authorized_keys*' -exec ls -l {} + -exec cat {} +
sudo grep -rEv '^[[:space:]]*(#|$)' /etc/ssh/sshd_config /etc/ssh/sshd_config.d
getent passwd | grep -v -e nologin -e /bin/false
getent group sudo docker
```

**Things that run by themselves.** The app installs only `portfolio-digest-akahu.timer`, and
only the user that runs it needs to be in the `linger` folder:

```sh
sudo ls -la /etc/crontab /etc/cron.* /var/spool/cron/crontabs
sudo systemctl list-timers --all
sudo sh -c 'find /etc/systemd /root/.config/systemd /home/*/.config/systemd -newermt "60 days ago" -ls'
sudo ls /var/lib/systemd/linger
```

**Docker.** This app has the containers `db`, `backup`, `scheduler`, `web` and sometimes a
stopped `migrate`; the networks `data`, `egress` and `dashboard`; and the volumes `pgdata` and
`scheduler-state`. Compare image digests with `compose.yaml` and `Dockerfile` on GitHub:

```sh
docker ps -a --no-trunc
docker images --digests
docker network ls
docker volume ls
```

**The checkout.** Only `schedules.toml` should be changed, and only `.env` and the backup
folder should be extra. There should be no `compose.override.yaml` you did not write, and
nothing in `.git/hooks` that does not end in `.sample`:

```sh
cd ~/portfolio-digest
git status --ignored
ls .git/hooks
cat .git/config
```

**Accounts.** Look for devices, users and keys you do not know in the Tailscale admin console,
and in each provider account you changed in step 3.

## 5. Bring it back

1. Reconnect the network, with the keyboard and screen still connected. If your old SSH keys are
   still in `authorized_keys`, [test the new key and delete them](#changing-your-own-ssh-key) now,
   before anything else. Then install operating system updates.
2. Rejoin Tailscale with `sudo tailscale up`. Sign in with your own account, not with a saved
   key. Check that your new SSH key signs in from another computer, with the same test but the
   server's Tailscale address. Then delete any old lines still in `authorized_keys`: if
   SSH answers only over Tailscale, the test in step 1 could not work. Only then take the keyboard
   and screen away.
3. Put the replacements from step 3 in `.env`, and
   [change the database passwords](#changing-the-database-passwords) to match. A database made
   by a reinstall already has the new ones.
4. Run `tailscale ip -4`. The server is a new device, so its address may have changed. If so,
   update `DASHBOARD_BIND` and `DASHBOARD_HOSTNAMES` in `.env`, and `DEPLOY_HOST` and
   `DEPLOY_KNOWN_HOSTS` in Sekreton.
5. Check that the release you are about to run is one you trust, then rebuild it and check the
   database. Leave out `web` if you do not use the dashboard:

   ```sh
   cd ~/portfolio-digest
   docker compose build --pull --no-cache migrate scheduler web
   docker compose up -d --no-deps --force-recreate --wait db
   docker compose run --rm migrate health
   ```

   Only if the last line starts with `OK`, recreate everything else, again without `web` if you
   do not use it:

   ```sh
   docker compose up -d --no-deps --force-recreate backup scheduler web
   scripts/check-compose-networks.sh
   ```

6. Check that it works with the new secrets: sign in to the dashboard, look at
   `docker compose logs scheduler backup`, and start the Akahu timer again if you use it.
7. Take a fresh backup with `docker compose run --rm backup --once`, and encrypt an off-site
   copy with the new key.
8. Write down what happened, what you replaced and when. For the next few weeks, watch for
   sign-ins you do not recognise at each provider.
