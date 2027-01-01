# TinyStack Fleet

**Several small, isolated self-hosted Supabase backends on one server, with backups
that are checked by actually restoring them.**

![Restore drill: PASS for a good backup, FAIL for a truncated dump and a missing storage file](docs/demo.gif)

*Real recording from a Docker Desktop run (waiting time between outputs is shortened in the GIF; real restore times are printed).*

## The problem

Running several small apps with self-hosted Supabase means copying the official
Docker template, separating ports and keys, and keeping databases apart. Every copy
runs the full set of services whether the app needs them or not. And a backup is
only a guess until someone restores it and checks that users, access rights and
uploaded files still work.

**Who it is for:** independent developers and small teams who host a few trusted
apps, such as mobile app backends, on a single Linux VPS.

> **v0.2 / preview.** Not ready for production. Tested with two small live apps on
> one Docker Desktop setup; see [VERIFICATION.md](VERIFICATION.md) and
> [Preview limitations](#preview-limitations). Review the security notes before
> exposing a deployment.

## Features

- **Only the services each app needs.** Every app gets database, Auth, REST and a
  gateway. Optional features: Realtime, Storage + imgproxy, Studio + Meta,
  Functions and pooler.
- **Isolation per app.** Each app has its own PostgreSQL, Docker Compose project,
  network, volumes, passwords and legacy HS256 API keys. Gateways listen on
  loopback only.
- **No collisions between fleets.** A fleet prefix and a per-user registry keep
  project names and ports unique. `add` adds an app without changing existing keys.
- **Configuration checks.** `check` detects shared networks, Docker socket mounts,
  public ports, shared or default secrets and loose file permissions.
- **Restore verification per app.** `verify` restores a backup into a throw-away
  Postgres and checks table row counts, auth users, row level security (policies
  present and actually enforced for sample users and anon) and storage files.
- **Pinned template.** Files are checked against a fixed Supabase commit, and
  unknown keys in `.env.example` stop generation.

## Quick start (about 5 minutes, without image pulls)

Requirements: Python 3.11+ with `venv` and pip, Git, and Docker with the Compose
plugin to start stacks. On Debian and Ubuntu, if creating the virtual environment
fails, install the `python3-venv` package. Planning, generating and checking a
fleet do not need Docker.

```sh
git clone https://github.com/nickbzzzz-wq/tinystack-fleet.git
cd tinystack-fleet

git clone --filter=blob:none --no-checkout https://github.com/supabase/supabase.git upstream
git -C upstream sparse-checkout init --cone
git -C upstream sparse-checkout set docker
git -C upstream checkout e8ff22121786a9cabc457f991259ad37e57983d7

python3 -m venv .venv
. .venv/bin/activate
pip install -e .

# Use the same prefix for plan and init, otherwise plan shows the default ts- names
tinystack-fleet plan examples/fleet.json --prefix demo
tinystack-fleet init examples/fleet.json --template upstream/docker --output fleet-out --prefix demo
tinystack-fleet check fleet-out
```

`examples/fleet.json` prepares three apps named `notes`, `chat` and `gallery` on
ports 18000 to 18002. `check` should print
`Configuration checks passed for 3 projects. No runtime tests performed.`
If Docker is not available, `init` and `check` warn that they skipped the check
for existing containers, volumes and networks.

Optionally, add another app and check the fleet again. Existing apps and their
keys stay unchanged:

```sh
tinystack-fleet add fleet-out --template upstream/docker --name reports --features storage
tinystack-fleet check fleet-out
```

Start, inspect and stop the apps:

```sh
tinystack-fleet up fleet-out
tinystack-fleet status fleet-out
tinystack-fleet backup fleet-out gallery
tinystack-fleet verify "$(ls -t fleet-out/backups/gallery/*.tar.gz | head -n 1)"
tinystack-fleet down fleet-out
```

`backup` and `verify` need Docker. `verify` only tests the backup in a temporary
database; it does not change the running app. `down` stops and removes the
containers but keeps the data and the registry entries. To remove this disposable test fleet's containers and data volumes and free its names and ports, use `tinystack-fleet down fleet-out --volumes --forget`.
Deleting the `fleet-out` directory alone does not free its names and ports in the
registry.

These commands run Docker Compose with an explicit project name, directory,
compose file and env file, and with a clean environment. Variables left in your
shell, such as `JWT_SECRET` or `COMPOSE_PROJECT_NAME`, cannot override the
generated `.env`.

**Platforms:** TinyStack Fleet is built for Linux servers. On Windows, run it in
WSL2 or in a Linux container. Native Windows Python does not provide the same file
permissions and symlink behaviour.

## Restore drill demo

The demo uses fictional data only. It seeds two users, a table where each user can
read only their own rows, and one storage file. It then verifies a good backup and
two deliberately damaged copies. Run it only against a disposable app with storage
enabled. See [docs/demo.md](docs/demo.md) for a full walkthrough.

```sh
python3 tests/demo_restore_drill.py fleet-out gallery
```

Condensed results of a live run on 2027-01-01:

```text
=== good backup ===
  [PASS] archive readable
  [PASS] checksums: 3 files match
  [PASS] restore: restored in 49.0s
  [PASS] table row counts: 45 tables match
  [PASS] auth users: 2 users present
  [PASS] RLS policies: 1 policies match
  [PASS] RLS enforced: own rows readable, hidden from other users/anon
  [PASS] storage files: 1 files, 1 objects match
  restore duration: 49.0s
RESULT: PASS (backup is usable)

=== truncated database dump ===
  [FAIL] restore: pg_restore failed: could not read from input file: end of file
RESULT: FAIL (backup is broken)

=== deleted storage file ===
  [FAIL] storage files: storage object demo/hello.txt has no file in the backup
RESULT: FAIL (backup is broken)
```

Across the live run, verification took 37 to 54 seconds, mostly to start the
temporary Postgres. The backup itself took 8.2 seconds.

## Memory usage

Measured with `docker stats` while two test apps ran together on 2027-01-01
(Docker 29.9.2). All 14 containers were running or healthy within about a minute
with images already downloaded.

| App | Services | Total memory | Largest services |
| --- | --- | --- | --- |
| a: core + storage | 6 | about 293 MiB | db 122, storage 83, api-gw 35 MiB |
| b: core + storage + Studio | 8 | about 642 MiB | Studio 252, db 120, meta 107 MiB |

These are idle test apps with almost no data. Real usage depends on load.

## Architecture

```mermaid
flowchart LR
    M[Fleet manifest] --> A[App A: Compose project]
    M --> B[App B: Compose project]
    A --> X[Own DB, network, keys]
    B --> Y[Own DB, network, keys]
    A -- backup --> Z["Archive: dump, roles, storage, manifest"]
    Z -- verify --> T["Temporary isolated Postgres"]
    T --> C["Checks: rows, auth users, RLS, storage files"]
```

Each app's containers share only that app's network. The temporary database used
by verification has its own internal network and no published ports.

## Commands

| Command | Purpose |
| --- | --- |
| `plan MANIFEST [--prefix NAME]` | Show project names, ports and services |
| `init MANIFEST --template DIR --output DIR [--prefix NAME]` | Create a new fleet |
| `add FLEET --template DIR --name APP [--features ...]` | Add an app without changing existing keys |
| `check FLEET` | Check generated configuration and separation |
| `up FLEET [APP]` | Pre-flight checks, then start |
| `status FLEET [APP]` | Show container states |
| `down FLEET [APP] [--volumes] [--forget]` | Stop; `--volumes` deletes that project's data |
| `backup FLEET APP [--output DIR]` | Database dump + storage files + manifest |
| `verify ARCHIVE` | Restore into a temporary database and check it |

Exit codes of `verify`: 0 = PASS, 2 = FAIL (backup broken), 1 = error before checking.

## Manifest

```json
{
  "prefix": "demo",
  "start_port": 18000,
  "apps": [
    {"name": "notes", "features": []},
    {"name": "chat", "features": ["realtime"]},
    {"name": "gallery", "features": ["storage", "studio"]}
  ]
}
```

The prefix defaults to `ts`. Compose project names are `<prefix>-<app>`.
Choose a different prefix and different ports for every fleet on the same server.
The registry lives in `$TINYSTACK_FLEET_STATE_DIR`, or
`$XDG_STATE_HOME/tinystack-fleet`, or `~/.local/state/tinystack-fleet`.

An app can set `port`, `public_url` (HTTPS origin) and `site_url`.
The [included example](examples/fleet.json) has no `prefix` field, so the quick
start passes `--prefix demo` on the command line.

## Pinned template

`init` accepts the official Supabase Docker template at commit
`e8ff22121786a9cabc457f991259ad37e57983d7`. It compares SHA-256 checksums of the
files it copies and refuses a different template unless you pass
`--allow-unpinned-template` after reviewing the differences. Unknown keys in
`.env.example` stop generation, so a new upstream secret is never copied silently.
`fleet.json` records the tool version, the Supabase commit and a template checksum.

## What `check` looks at

Project names and ports, loopback-only gateway binding, no published database or
pooler ports, no `network_mode`, `privileged`, `cap_add`, `extra_hosts` or other
options outside an allowlist, no shared or external networks, no Docker socket or
host bind mounts, no floating `:latest` images, unique secrets across apps
(including Vault, Realtime, Storage S3 and dashboard secrets), no secret of one app
inside another app, known upstream default secrets, JWT signatures, and `.env`
and directory permissions on POSIX systems. `check` also warns when shell
variables would override `.env`.

## HTTPS example

`init` writes `Caddyfile.example`. It proxies only public API paths
(`/auth/v1/*`, `/rest/v1/*`, `/graphql/v1`, `/storage/v1/*`, `/realtime/v1/*`,
and `/functions/v1/*` when Functions is enabled). Studio, `/pg/` and `/mcp`
return 404 through the proxy. Open Studio through an SSH tunnel to the loopback port:

```sh
ssh -L 18002:127.0.0.1:18002 SERVER
# then open http://127.0.0.1:18002
```

Replace the `example.com` names with your domains. Rate limiting, SMTP and
firewall rules are still your responsibility.

## Backups and restore verification

`backup` runs `pg_dump` inside the app's database container and stores the dump,
database roles without passwords, the app's storage files, and `manifest.json`
with row counts, auth user ids, RLS policies, RLS probe results, storage metadata
and SHA-256 checksums. The archive has mode 0600 and is not encrypted. Secrets
from `.env` are not included; keep `.env` separately.

If the app has no RLS policies, or no sample user whose rows are private, the RLS
enforcement check is reported as SKIP rather than PASS. The temporary container
and network are always removed.

Run verification daily with cron or systemd: see [docs/backup-timer.md](docs/backup-timer.md).

## Preview limitations

TinyStack Fleet is a preview and is **not ready for production**. There is no
promise of stability: commands, configuration and the backup format may change
between versions.

### What `verify` checks

- **Checksums.** The archive can be read, and the SHA-256 checksums of the
  database dump, roles and storage files match the backup manifest.
- **Full database restore.** `pg_restore` restores the whole dump into a
  temporary isolated Postgres container, stopping on the first error. Database
  roles are restored first (errors for roles that already exist are ignored).
- **Table row counts.** Every recorded table exists and has the same number of
  rows as before the backup.
- **Auth users.** The count and IDs of users in `auth.users` match.
- **Row level security.** RLS policies match the recorded ones, and RLS is still
  enabled on the same tables. A read probe for sample users (up to 5) and anon
  on up to 25 tables checks that private rows are visible to their owner and
  hidden from other users and anon. This probe can report SKIP when there is no
  suitable sample data.
- **Storage objects and files.** The restored `storage.objects` rows match the
  manifest and correspond to the files in the backup. Each storage file's
  SHA-256 is compared with the value recorded at backup time. The check does not
  upload the files back into a running Storage service.
- **Restore time.** The report shows how long it took to start the temporary
  Postgres and restore the database.

### What `verify` does not check yet

- **Edge Functions code.** The functions volume is not backed up or restored.
- **Realtime configuration.** Realtime settings and behaviour are not verified.
- **Secrets in `.env`.** Passwords, JWT secrets and other `.env` values are not
  backed up. Save each app's `.env` separately in a secure place.
- **Studio and Meta state.** Studio data and postgres-meta state are not verified.
- **Logical, app-level correctness.** Matching row counts do not prove that every
  value is correct. It does not start the full stack, sign users in through Auth,
  or run your application.
- **Large database performance.** Restore time, memory and disk use have not been
  measured on large databases.
- **Point-in-time recovery.** Only the snapshot taken by a backup can be verified.
- **Multi-user registry.** The registry is per Linux user by default. Several
  users sharing one server are not coordinated automatically.

**Backup archives are not encrypted.** They contain user data and uploaded files.
The file mode is 0600, but anyone who can read or copy an archive can read its
contents. Store archives securely and restrict access to them. Encryption is on
the [roadmap](#roadmap).

Live testing has been done on one Docker Desktop setup with two small apps.
Realtime, Functions, pooler and HTTPS through Caddy have not been tested live.

## Related projects

[Supascale](https://github.com/LambdaSoftworks/Supascale),
[BackupDrill](https://github.com/backupdrill/cli) and
[SBfleet](https://github.com/Pepinko81/sbfleet) also exist, and restore
verification is not unique to TinyStack Fleet. SBfleet, for example, manages
separate self-hosted stacks and offers encrypted backups with restore checks.
TinyStack Fleet focuses on small apps with only the services they need, and on
regular restore checks of each self-hosted Supabase project's database and
storage files: auth users,
data access rights that are actually enforced, and real storage files.

## Roadmap

- Encrypted off-site backups to S3 or Backblaze B2.
- Scheduled drill reports by email or Telegram webhook.
- Upgrade helper that runs a restore drill before an upgrade.
- Backup and restore of the functions volume.
- A registry shared by several users on one server.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) for tests and pull requests. CI runs unit
tests with mocked Docker calls and Ruff.

Do not put untrusted apps on the same host as trusted ones. Signup is disabled by
default. To report a vulnerability, follow [SECURITY.md](SECURITY.md).

## License

MIT. Generated projects contain files from the official Supabase template, which
is licensed separately (Apache 2.0). TinyStack Fleet is not affiliated with Supabase.
