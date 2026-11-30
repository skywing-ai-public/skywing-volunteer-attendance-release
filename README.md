# Volunteer Attendance

[繁體中文](README.zh-TW.md) · [License](LICENSE) · [Security](SECURITY.md)

An Apache-2.0, self-hosted attendance tool for nonprofits, schools and
community groups. Volunteers bind to a preloaded roster and check in or out
from LINE. The application stores exact seconds, provides monthly totals and
flags overnight exceptions. The Traditional Chinese admin interface includes
duplicate protection, audited corrections, spreadsheet import and a scoped
four-sheet Excel export.

FastAPI handles the signed Messaging API webhook and the web dashboard.
SQLite stores the roster, historical group, attendance and audit. A master
administrator uses a password. With optional official LINE Login, ★ gives a
named roster appointee read-only access to one group and ★★★★ gives one
appointee read-only access to all four. Appointments do not change the
volunteer's check-in group. A revoked appointment loses access immediately.

![Synthetic attendance query in the Traditional Chinese dashboard](docs/preview/attendance.png)

## Try it locally

Use Python 3.12–3.14 with SQLite and pip. From an extracted source tree:

```sh
python -m venv .venv
# macOS/Linux
. .venv/bin/activate
# Windows PowerShell instead: .venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m pip check
python -m pytest -q
python -m demo --sample
```

Open `http://127.0.0.1:8093/admin` using the temporary credentials printed in
the terminal. Omit `--sample` for an empty roster. The demo uses loopback,
HTTP Basic and a temporary database. It makes no LINE calls and cannot be a
public service. Tests exercise the production HTTPS form, signed webhook,
mock OAuth, import, roles, report and restore. See [validation](VALIDATION.md)
for scope and reproducible checks.

## Self-host

1. Install `requirements.txt` in a virtual environment as a dedicated,
   unprivileged service user. Put private state and credentials outside the
   source tree. Use a private credential directory and credential files
   readable only by the service user (POSIX 0700/0600 or equivalent ACL).
2. Copy [the example settings](deploy/settings.env.example) outside the
   checkout. Set a bare, lowercase HTTPS DNS origin, an absolute database path,
   the service time zone, group labels, identity field labels, role labels,
   organization and actual privacy contact and retention terms. Changing the
   identity labels does not change the numeric constraints or the stored
   identity key. Group labels seed a fresh database; edit existing groups in
   the admin settings.
3. Create your own LINE Messaging API channel and dedicated Official Account.
   Register `https://YOUR-HOST/webhook` and enable Webhook. Turn off built-in
   auto-responses if the app should be the only responder. Set the matching
   Basic ID in the example settings. Inside the credential directory create
   `line-channel-secret`, `line-access-token`, `admin-user` and
   `admin-password` as UTF-8 files. Use a unique random administrator password
   of at least 16 characters with an English letter and digit.
4. For LINE web sign-in, create a LINE Login v2.1 web channel under the **same
   provider** as Messaging API. Publish it for your intended audience and
   register exactly `https://YOUR-HOST/admin/line/callback`. Put its separate
   credentials in `line-login/channel-id` and `line-login/channel-secret`
   inside the credential directory. To disable LINE web sign-in, omit that
   subdirectory. LINE hosts the QR and mobile authorization flow.
5. Source your private settings and start one worker behind an HTTPS reverse
   proxy. Use a supervisor to restart the process and keep the local port
   private. Configure the proxy to replace source and scheme headers, set the
   request limit, and disable any request logging or tracing that could
   capture OAuth query strings. See [the example proxy](deploy/nginx.example.conf).

```sh
. /path/to/private-settings.env
python -m uvicorn sva.production:build --factory --host 127.0.0.1 --port 8093 \
  --http h11 --workers 1 --proxy-headers --forwarded-allow-ips 127.0.0.1 --no-access-log
```

Review `/privacy` and perform the LINE console webhook verification. Before
operational use, test both attendance actions and, if enabled, a real LINE
login with an authorized synthetic appointment. Do not make group leaders
share the administrator password. A restart ends existing web sessions.

### Rich Menu

Create the included original sample art with `python -m tools.menu_image
/path/to/menu.png`; or create a licensed 2500×843 PNG within 1 MiB. The sample's
paired arrows mark check-in and check-out, and the lower clock marks monthly
hours. Label the buttons in your user instructions. The helper validates the
account, webhook and layout, then publishes the three postback actions.
Use a new private state file path for publish so the previous default can be
restored. The operators own and administer the target account.

```sh
python -m deploy.menu verify /path/to/private-menu-state
python -m deploy.menu publish /path/to/private-menu-state --image /path/to/menu.png
python -m deploy.menu restore /path/to/private-menu-state
```

### Daily operations and recovery

Download the roster template from **義工名冊**, or paste the same three columns
from a spreadsheet. Select the group(s), preview row outcomes and explicitly
confirm. Volunteers then send one message with the three values separated by
spaces. Members of a single selected group receive that group as their
default; multiple groups require an explicit default. Use **出勤查詢** to
filter by date/month, group, name and status and export the same scope.
Use **異常與補登** for audited adjustments and **統計報表** for summaries.

Before appointing a group leader or president, confirm the linked LINE account
with the volunteer in person. Roster binding alone does not verify identity.
Changing or clearing the LINE binding revokes the appointment and records
the reason in the audit log. Recheck the account before appointing again.
On upgrade, existing appointments without a LINE binding are revoked and audited.

Run regular encrypted backups under restricted access. The two destination
paths below must not exist and must live outside the source tree. Restore
into a separate path and verify before replacing any live database.

```sh
umask 077
python -m deploy.backup /private/data.sqlite /private/backup.sqlite /private/restore-check.sqlite
```

Before an upgrade, run `pip-audit` against the proposed lock, test a separate
environment and rehearse migration on a backed-up copy. Record baseline counts,
check integrity and pause writes before switching. Keep the old version and
pre-migration backup. If writes occurred after upgrading, preserve and
reconcile the new data before any rollback. Establish and execute your own
data and backup expiry policy; the app does not schedule destructive cleanup.

## Limits and support

v1 has four stable group slots, at most one leader per group and one global
read-only appointee. Identity is preloaded name plus two numeric fields, not
self-registration. The app uses one SQLite worker and in-memory web sessions.
It does not provide payroll, arbitrary HR models or high availability. LINE
platform quotas or charges, hosting and TLS administration remain the
operator's responsibility. The software is free to self-host. Deployment
services, unlimited messaging and an SLA are outside project support. This
project is independent of LINE.

Source and original example assets are Apache-2.0. See [NOTICE](NOTICE) and
[third-party inventory](THIRD_PARTY.md). Report sensitive issues through
[SECURITY.md](SECURITY.md).
