# Changelog

## 0.2.0 (preview)

- Fleet prefix and a server-side registry to avoid project name and port
  collisions between fleets; pre-flight checks of busy ports and existing
  Docker containers, volumes and networks.
- `add` adds an app to an existing fleet without changing existing keys.
- `check` now inspects networks, container options, Docker socket and host
  mounts, published ports, all per-app secrets, known default secrets and file
  permissions, and warns about shell variables that override `.env`.
- The Supabase template is pinned by commit and SHA-256 checksums; unknown keys
  in `.env.example` stop generation. `fleet.json` records tool version and commit.
- `up`, `down` and `status` run Docker Compose with explicit project settings
  and a clean environment.
- `backup` and `verify`: backup of database and storage files, restore into a
  temporary isolated Postgres, checks of row counts, auth users, RLS policies
  and enforcement, and storage files. Restore duration is reported.
- Example `Caddyfile.example` exposing only public APIs.
- Restore drill demo with fictional data, scheduled backup examples.
- CI runs unit tests and Ruff only. The Docker smoke workflow was removed.

### Fixed after the live Docker run

- The pinned template check now includes the 13 files that were missing because
  the list had been built from a partial copy. A full upstream checkout at the
  pinned commit is accepted.
- Restore verification now restores as the supabase_admin user, fixing
  "permission denied for vault.secrets".
- Backups now include roles.sql (pg_dumpall --roles-only --no-role-passwords),
  restored before the database dump, so missing roles no longer break the restore.
- The RLS policy query now pins search_path to pg_catalog, so policy text no longer
  differs between users and causes false mismatches.

## 0.1.0 (preview)

- Manifest-based feature and port planning.
- Fresh self-hosted Compose stack preparation with independent database credentials.
- Configuration, credentials and basic scope checks.
- Unit tests and a disposable two-stack Docker integration test.
