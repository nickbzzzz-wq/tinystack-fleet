# Verification

## 0.2.0 live run, 2027-01-01

Environment: Docker Desktop 29.9.2 with Compose v5.6.1, Linux VM with 16 GB RAM
and 20 CPUs. The tool ran inside a Linux container based on `docker:cli` with
Python 3. The Supabase template was pinned at commit
`e8ff22121786a9cabc457f991259ad37e57983d7`.

- Unit tests on Linux before the fixes described below: 76 passed, 2 skipped. On native
  Windows Python, tests involving symlinks, chmod and rename fail; use Linux,
  WSL2 or a Linux container.
- `init` and `check` passed for two apps: one with storage (6 services) and one
  with storage and Studio (8 services). A second `init` with the same prefix was
  refused by the registry pre-flight check.
- `up` started all 14 containers, running or healthy within about a minute with
  images already downloaded.
- Memory: about 293 MiB for the first app and about 642 MiB for the second.
- `backup` of the first app with demo data completed in 8.2 seconds: 45 tables,
  2 auth users, 1 RLS policy and 1 storage file.
- The restore drill passed: the good backup gave PASS, including RLS enforcement
  and storage files. A copy with a truncated dump and a copy with a deleted
  storage file both gave FAIL with the expected reasons. Restores took 37 to
  54 seconds, mostly to start the temporary Postgres.
- `down --volumes --forget` removed all test containers, volumes and networks.
  No temporary verification containers were left.

Issues found and fixed during this run are listed under 0.2.0 in
[CHANGELOG.md](CHANGELOG.md). The final drill above was run after those fixes.

Not yet covered by this run: Realtime, Functions and pooler in live operation,
HTTPS through Caddy, and large databases under load.

## 0.1.0, 2026-12-31

- Python 3.12: 15/15 unit tests passed.
- Built an installable wheel with setuptools.
- Generated three isolated configurations (4, 5 and 8 services) from the pinned
  official template and validated project names, local gateway ports, selected
  services and independent secrets and JWT signatures.
- Docker Compose v2.40.3: `config -q` passed for all three configurations.
- No containers were started at that time.
