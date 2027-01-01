"""Backup of one app and restore verification in a temporary isolated Postgres.

backup: pg_dump (custom format) through docker exec in the app's db container,
plus the app's storage files, packed into a timestamped .tar.gz with a manifest
and SHA-256 checksums. Secrets from .env are never written to the backup or logs.

verify: checksums, restore into a throw-away Postgres container on its own
internal network without host ports, then compare table row counts, auth users,
RLS policies and RLS behaviour for sample users, and storage metadata vs files.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import secrets
import shutil
import tarfile
import tempfile
import time
from pathlib import Path

import yaml

from . import __version__
from .cli import load_fleet, sha256_file
from .common import FleetError, run_docker
from .runtime import compose, project_dir, require_docker

BACKUP_FORMAT = 1
DB_USER = "postgres"
# The supabase/postgres image keeps vault, pgsodium and other internal objects owned by
# supabase_admin; only that superuser can restore a full dump into a fresh database.
RESTORE_USER = "supabase_admin"
VERIFY_DB = "tinystack_verify"
MAX_PROBE_USERS = 5
MAX_PROBE_TABLES = 25

COUNT_SQL = """
SELECT json_agg(json_build_array(n.nspname, c.relname,
  (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', n.nspname, c.relname),
                                      false, true, '')))[1]::text::bigint) ORDER BY 1, 2)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'm')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%';
"""

# Policy expressions are printed relative to the session search_path, which differs
# between database roles; pin it so names are always schema-qualified.
POLICIES_SQL = """
SET search_path TO pg_catalog;
SELECT coalesce(json_agg(json_build_array(schemaname, tablename, policyname, permissive, roles::text, cmd,
  coalesce(qual, ''), coalesce(with_check, '')) ORDER BY schemaname, tablename, policyname), '[]'::json)
FROM pg_policies;
"""

RLS_TABLES_SQL = """
SELECT coalesce(json_agg(json_build_array(n.nspname, c.relname, c.relforcerowsecurity)
  ORDER BY n.nspname, c.relname), '[]'::json)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relrowsecurity AND c.relkind IN ('r', 'p')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema');
"""

USERS_SQL = """
SELECT CASE WHEN to_regclass('auth.users') IS NULL THEN NULL
  ELSE (SELECT coalesce(json_agg(id::text ORDER BY id), '[]'::json) FROM auth.users) END;
"""

STORAGE_SQL = """
SELECT CASE WHEN to_regclass('storage.objects') IS NULL THEN NULL ELSE
  (SELECT coalesce(json_agg(json_build_array(bucket_id, name, coalesce(version, '')) ORDER BY bucket_id, name),
   '[]'::json) FROM storage.objects) END;
"""


def q_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def q_lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


# ---------------------------------------------------------------- SQL access

class SqlTarget:
    """Runs psql inside a container. mode 'compose' uses the app db service, 'exec' a container name."""

    def __init__(self, mode: str, *, directory: Path | None = None, project: str | None = None,
                 container: str | None = None, database: str = "postgres"):
        self.mode, self.directory, self.project = mode, directory, project
        self.container, self.database = container, database

    def psql(self, sql: str, database: str | None = None) -> str:
        db = database or self.database
        user = DB_USER if self.mode == "compose" else RESTORE_USER
        args = ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", db, "-At", "-c", sql]
        if self.mode == "compose":
            res = compose(self.directory, self.project, "exec", "-T", "db", *args, timeout=600)
        else:
            res = run_docker(["exec", self.container, *args], timeout=600)
        return (res.stdout or b"").decode("utf-8", "replace").strip()

    def json(self, sql: str):
        out = self.psql(sql)
        return json.loads(out) if out else None


def collect_state(target: SqlTarget) -> dict:
    tables = target.json(COUNT_SQL) or []
    users = target.json(USERS_SQL)
    policies = target.json(POLICIES_SQL) or []
    rls_tables = target.json(RLS_TABLES_SQL) or []
    objects = target.json(STORAGE_SQL)
    return {
        "tables": {f"{s}.{t}": int(n) for s, t, n in tables},
        "auth_users": None if users is None else {"count": len(users), "ids": users},
        "rls": {"policies": policies, "enabled_tables": rls_tables},
        "storage_objects": objects,
    }


def visible_count(target: SqlTarget, schema: str, table: str, role: str, sub: str | None):
    """Rows visible in one table when acting as a role, optionally as a given user."""
    claims = {"role": role}
    if sub:
        claims["sub"] = sub
    sql = (f"BEGIN READ ONLY; SET LOCAL ROLE {q_ident(role)}; "
           f"SELECT set_config('request.jwt.claims', {q_lit(json.dumps(claims))}, true); ")
    if sub:
        sql += f"SELECT set_config('request.jwt.claim.sub', {q_lit(sub)}, true); "
    sql += f"SELECT count(*) FROM {q_ident(schema)}.{q_ident(table)}; ROLLBACK;"
    try:
        out = target.psql(sql)
    except FleetError as exc:
        if "permission denied" in str(exc):
            return "denied"
        raise
    lines = [line for line in out.splitlines() if line.strip()]
    return int(lines[-1]) if lines else None


def rls_probes(target: SqlTarget, state: dict) -> list[dict]:
    users = (state.get("auth_users") or {}).get("ids") or []
    probes = []
    tables = [t for t in state["rls"]["enabled_tables"]][:MAX_PROBE_TABLES]
    for schema, table, _forced in tables:
        entry = {"table": f"{schema}.{table}", "users": {}, "anon": visible_count(target, schema, table, "anon", None)}
        for uid in users[:MAX_PROBE_USERS]:
            entry["users"][uid] = visible_count(target, schema, table, "authenticated", uid)
        probes.append(entry)
    return probes


def isolation_cases(probes: list[dict]) -> list[dict]:
    """Cases where one user sees rows that another user or anon does not see."""
    cases = []
    for p in probes:
        for uid, seen in p["users"].items():
            if not isinstance(seen, int) or seen <= 0:
                continue
            others = {u: v for u, v in p["users"].items() if u != uid}
            hidden_from_other = any(isinstance(v, int) and v < seen or v == "denied" for v in others.values())
            anon = p["anon"]
            hidden_from_anon = anon == "denied" or (isinstance(anon, int) and anon < seen)
            if hidden_from_other or hidden_from_anon:
                cases.append({"table": p["table"], "user": uid, "sees": seen,
                              "other_users": others, "anon": anon})
    return cases


# ---------------------------------------------------------------- storage files

def list_storage_files(root: Path) -> dict:
    files = {}
    if not root.is_dir():
        return files
    for item in sorted(root.rglob("*")):
        if item.is_symlink():
            continue
        if item.is_file():
            files[item.relative_to(root).as_posix()] = {"sha256": sha256_file(item), "size": item.stat().st_size}
    return files


def match_storage(objects, files: dict) -> list[str]:
    """Each storage.objects row must have a file whose path contains bucket and object name."""
    problems = []
    paths = list(files)
    used = set()
    for bucket, name, version in objects or []:
        needle = f"{bucket}/{name}"
        hits = [p for p in paths if needle in p and (not version or version in p)]
        if not hits:
            hits = [p for p in paths if needle in p]
        if not hits:
            problems.append(f"storage object {bucket}/{name} has no file in the backup")
        else:
            used.update(hits)
    return problems


# ---------------------------------------------------------------- backup

def db_image(directory: Path) -> str:
    cfg = yaml.safe_load((directory / "docker-compose.yml").read_text(encoding="utf-8"))
    return cfg["services"]["db"]["image"]


def backup_command(args) -> int:
    fleet = Path(args.directory)
    _, apps = load_fleet(fleet)
    app = next((a for a in apps if a["name"] == args.app), None)
    if app is None:
        raise FleetError(f"unknown app: {args.app}")
    directory = project_dir(fleet, app["name"])
    require_docker()
    out_dir = Path(args.output) if args.output else fleet / "backups" / app["name"]
    out_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(out_dir, 0o700)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    archive = out_dir / f"{app['name']}-{stamp}.tar.gz"
    if archive.exists():
        archive = out_dir / f"{app['name']}-{stamp}-{secrets.token_hex(2)}.tar.gz"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="tinystack-backup-") as tmp:
        work = Path(tmp)
        target = SqlTarget("compose", directory=directory, project=app["project"])
        state = collect_state(target)
        state["rls"]["probes"] = rls_probes(target, state)
        dump = work / "database.dump"
        with open(dump, "wb") as f:
            compose(directory, app["project"], "exec", "-T", "db", "pg_dump", "-U", DB_USER, "-d", "postgres",
                    "-Fc", stdout=f, timeout=3600)
        if dump.stat().st_size == 0:
            raise FleetError("database dump is empty")
        # Role definitions (no passwords) so the restore can recreate grants for
        # roles that the Supabase init scripts normally create.
        roles = work / "roles.sql"
        with open(roles, "wb") as f:
            compose(directory, app["project"], "exec", "-T", "db", "pg_dumpall", "-U", DB_USER, "--roles-only",
                    "--no-role-passwords", stdout=f, timeout=600)
        storage_src = directory / "volumes" / "storage"
        files = list_storage_files(storage_src)
        manifest = {
            "format": BACKUP_FORMAT,
            "tool": "tinystack-fleet",
            "tool_version": __version__,
            "app": app["name"],
            "project": app["project"],
            "created_utc": stamp,
            "db_image": db_image(directory),
            "database": "postgres",
            "dump_format": "pg_dump custom",
            **state,
            "storage_files": files,
            "storage_enabled": "storage" in app["services"],
        }
        checksums = {"database.dump": sha256_file(dump), "roles.sql": sha256_file(roles)}
        for rel, info in files.items():
            checksums["storage/" + rel] = info["sha256"]
        manifest["checksums"] = checksums
        (work / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp_archive = work / "backup.tar.gz"
        with tarfile.open(tmp_archive, "w:gz") as tar:
            tar.add(work / "manifest.json", arcname="manifest.json")
            tar.add(dump, arcname="database.dump")
            tar.add(roles, arcname="roles.sql")
            for rel in files:
                tar.add(storage_src / rel, arcname="storage/" + rel)
        fd = os.open(archive, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as dst, open(tmp_archive, "rb") as src:
            shutil.copyfileobj(src, dst)
    users = state["auth_users"]["count"] if state["auth_users"] else 0
    print(f"Backup written: {archive}")
    print(f"  tables: {len(state['tables'])}, auth users: {users}, "
          f"RLS policies: {len(state['rls']['policies'])}, storage files: {len(files)}")
    print(f"  sha256: {sha256_file(archive)}")
    print(f"  took {time.monotonic() - started:.1f}s. Secrets from .env are not included; keep .env separately.")
    return 0


# ---------------------------------------------------------------- verify

def safe_extract(archive: Path, dest: Path):
    with tarfile.open(archive, "r:gz") as tar:
        for m in tar.getmembers():
            p = Path(m.name)
            if p.is_absolute() or ".." in p.parts or not (m.isfile() or m.isdir()):
                raise FleetError(f"unsafe path in backup archive: {m.name}")
        try:
            tar.extractall(dest, filter="data")
        except TypeError:  # pragma: no cover - Python without extraction filters
            tar.extractall(dest)


class TempPostgres:
    """Throw-away Postgres container: random name, own internal network, no host ports."""

    def __init__(self, image: str, password: str):
        token = secrets.token_hex(6)
        self.image = image
        self.password = password
        self.name = f"tinystack-verify-{token}"
        self.network = f"tinystack-verify-net-{token}"
        self.created_network = False
        self.created_container = False

    def __enter__(self):
        try:
            run_docker(["network", "create", "--internal", self.network], timeout=60)
            self.created_network = True
            run_docker(["run", "-d", "--name", self.name, "--network", self.network,
                        "-e", "POSTGRES_PASSWORD", "-e", "POSTGRES_DB=postgres", self.image],
                       env={**_docker_env(), "POSTGRES_PASSWORD": self.password}, timeout=600)
            self.created_container = True
            self.wait_ready()
        except BaseException:
            self.cleanup()
            raise
        return self

    def wait_ready(self, timeout=180):
        deadline = time.monotonic() + timeout
        stable = 0
        while time.monotonic() < deadline:
            res = run_docker(["exec", self.name, "pg_isready", "-U", "postgres", "-h", "127.0.0.1"],
                             timeout=30, check=False)
            if res.returncode == 0:
                stable += 1
                # The image runs init scripts and restarts once; require consecutive successes.
                if stable >= 3:
                    return
            else:
                stable = 0
            time.sleep(2)
        raise FleetError("temporary Postgres did not become ready")

    def cleanup(self):
        if self.created_container:
            run_docker(["rm", "-f", "-v", self.name], timeout=120, check=False)
            self.created_container = False
        if self.created_network:
            run_docker(["network", "rm", self.network], timeout=60, check=False)
            self.created_network = False

    def __exit__(self, *exc):
        self.cleanup()
        return False


def _docker_env():
    from .runtime import clean_environment
    return clean_environment()


def restore_roles(pg: TempPostgres, roles: Path) -> None:
    """Create roles from the backup. Roles that already exist in the image only raise
    harmless "already exists" errors, so errors do not stop this step."""
    run_docker(["exec", "-i", pg.name, "psql", "-X", "-q", "-U", RESTORE_USER, "-d", "postgres",
                "-v", "ON_ERROR_STOP=0"], input_bytes=roles.read_bytes(), timeout=600, check=False)


def restore_dump(pg: TempPostgres, dump: Path, roles: Path | None = None) -> tuple[bool, str]:
    if roles is not None:
        restore_roles(pg, roles)
    run_docker(["exec", pg.name, "dropdb", "-U", RESTORE_USER, "--if-exists", VERIFY_DB], timeout=120, check=False)
    run_docker(["exec", pg.name, "createdb", "-U", RESTORE_USER, "-T", "template0", VERIFY_DB], timeout=120)
    with open(dump, "rb") as f:
        data = f.read()
    res = run_docker(["exec", "-i", pg.name, "pg_restore", "-U", RESTORE_USER, "-d", VERIFY_DB, "--exit-on-error",
                      "--no-owner"], input_bytes=data, timeout=3600, check=False)
    err = (res.stderr or b"").decode("utf-8", "replace").strip()
    return res.returncode == 0, err[-600:]


def compare_tables(expected: dict, actual: dict) -> list[str]:
    problems = []
    for name, count in sorted(expected.items()):
        if name not in actual:
            problems.append(f"table {name} missing after restore")
        elif actual[name] != count:
            problems.append(f"table {name}: {actual[name]} rows after restore, {count} in manifest")
    return problems


def compare_policies(expected: dict, actual: dict) -> list[str]:
    problems = []
    exp = {tuple(p[:3]): p for p in expected.get("policies", [])}
    act = {tuple(p[:3]): p for p in actual.get("policies", [])}
    for key in sorted(set(exp) - set(act)):
        problems.append(f"RLS policy {'.'.join(key[:2])}:{key[2]} missing after restore")
    for key in sorted(set(act) - set(exp)):
        problems.append(f"unexpected RLS policy {'.'.join(key[:2])}:{key[2]} after restore")
    for key in sorted(set(exp) & set(act)):
        if exp[key] != act[key]:
            problems.append(f"RLS policy {'.'.join(key[:2])}:{key[2]} differs from manifest")
    exp_t = {tuple(t[:2]) for t in expected.get("enabled_tables", [])}
    act_t = {tuple(t[:2]) for t in actual.get("enabled_tables", [])}
    for key in sorted(exp_t - act_t):
        problems.append(f"row level security no longer enabled on {'.'.join(key)}")
    return problems


def compare_probes(expected: list[dict], actual: list[dict]) -> list[str]:
    problems = []
    act = {p["table"]: p for p in actual}
    for p in expected:
        a = act.get(p["table"])
        if a is None:
            problems.append(f"RLS probe table {p['table']} missing after restore")
            continue
        if a["anon"] != p["anon"]:
            problems.append(f"{p['table']}: anon sees {a['anon']} rows, manifest says {p['anon']}")
        for uid, seen in p["users"].items():
            got = a["users"].get(uid, "missing")
            if got != seen:
                problems.append(f"{p['table']}: user {uid[:8]} sees {got} rows, manifest says {seen}")
    for case in isolation_cases(expected):
        a = act.get(case["table"])
        if not a:
            continue
        own = a["users"].get(case["user"])
        if not isinstance(own, int) or own <= 0:
            problems.append(f"{case['table']}: sample user {case['user'][:8]} cannot read own rows")
            continue
        for uid, seen in case["other_users"].items():
            got = a["users"].get(uid)
            if isinstance(seen, int) and seen < case["sees"] and isinstance(got, int) and got >= own:
                problems.append(f"{case['table']}: another user {uid[:8]} can read the sample user's rows")
            if seen == "denied" and got != "denied":
                problems.append(f"{case['table']}: another user {uid[:8]} is no longer denied")
        if case["anon"] == "denied" and a["anon"] != "denied":
            problems.append(f"{case['table']}: anon is no longer denied")
        elif isinstance(case["anon"], int) and case["anon"] < case["sees"] and \
                isinstance(a["anon"], int) and a["anon"] >= own:
            problems.append(f"{case['table']}: anon can read the sample user's rows")
    return problems


def verify_backup(archive: Path, *, temp_factory=TempPostgres) -> tuple[bool, list[tuple[str, str, str]], dict]:
    """Return (ok, [(check, PASS/FAIL/SKIP, detail)], info)."""
    archive = Path(archive)
    results: list[tuple[str, str, str]] = []
    info: dict = {}
    if not archive.is_file():
        raise FleetError(f"backup not found: {archive}")
    with tempfile.TemporaryDirectory(prefix="tinystack-verify-") as tmp:
        work = Path(tmp)
        try:
            safe_extract(archive, work)
            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
        except (tarfile.TarError, EOFError, OSError, json.JSONDecodeError) as exc:
            results.append(("archive readable", "FAIL", f"cannot read backup: {exc}"))
            return False, results, info
        results.append(("archive readable", "PASS", f"app {manifest.get('app')}, created {manifest.get('created_utc')} UTC"))

        bad = []
        for rel, digest in manifest.get("checksums", {}).items():
            p = work / rel
            if not p.is_file():
                bad.append(f"{rel} missing")
            elif sha256_file(p) != digest:
                bad.append(f"{rel} checksum mismatch")
        stored = {p.relative_to(work).as_posix() for p in (work / "storage").rglob("*") if p.is_file()} \
            if (work / "storage").is_dir() else set()
        for rel in sorted(stored - set(manifest.get("checksums", {}))):
            bad.append(f"{rel} not listed in manifest")
        results.append(("checksums", "FAIL" if bad else "PASS", "; ".join(bad) or
                        f"{len(manifest.get('checksums', {}))} files match"))

        dump = work / "database.dump"
        if not dump.is_file():
            results.append(("restore", "FAIL", "database.dump missing"))
            return False, results, info
        password = secrets.token_hex(16)
        started = time.monotonic()
        try:
            with temp_factory(manifest["db_image"], password) as pg:
                roles = work / "roles.sql"
                ok, err = restore_dump(pg, dump, roles if roles.is_file() else None)
                info["restore_seconds"] = time.monotonic() - started
                if not ok:
                    results.append(("restore", "FAIL", f"pg_restore failed: {err or 'unknown error'}"))
                    return False, results, info
                results.append(("restore", "PASS", f"restored in {info['restore_seconds']:.1f}s"))
                target = SqlTarget("exec", container=pg.name, database=VERIFY_DB)
                actual = collect_state(target)

                problems = compare_tables(manifest.get("tables", {}), actual["tables"])
                results.append(("table row counts", "FAIL" if problems else "PASS", "; ".join(problems[:8]) or
                                f"{len(manifest.get('tables', {}))} tables match"))

                exp_users = manifest.get("auth_users")
                if exp_users is None:
                    results.append(("auth users", "SKIP", "backup has no auth schema"))
                elif actual["auth_users"] is None:
                    results.append(("auth users", "FAIL", "auth.users missing after restore"))
                elif actual["auth_users"]["count"] != exp_users["count"] or \
                        sorted(actual["auth_users"]["ids"]) != sorted(exp_users["ids"]):
                    results.append(("auth users", "FAIL", f"{actual['auth_users']['count']} users after restore, "
                                                          f"{exp_users['count']} in manifest"))
                else:
                    results.append(("auth users", "PASS", f"{exp_users['count']} users present"))

                exp_rls = manifest.get("rls", {})
                problems = compare_policies(exp_rls, actual["rls"])
                results.append(("RLS policies", "FAIL" if problems else "PASS", "; ".join(problems[:8]) or
                                f"{len(exp_rls.get('policies', []))} policies match"))

                exp_probes = exp_rls.get("probes", [])
                if not exp_rls.get("policies"):
                    results.append(("RLS enforced", "SKIP", "no RLS policies in this app"))
                else:
                    actual["auth_users"] = actual["auth_users"] or {"count": 0, "ids": []}
                    act_probes = rls_probes(target, actual)
                    problems = compare_probes(exp_probes, act_probes)
                    cases = isolation_cases(exp_probes)
                    if problems:
                        results.append(("RLS enforced", "FAIL", "; ".join(problems[:8])))
                    elif not cases:
                        results.append(("RLS enforced", "SKIP", "behaviour matches manifest, but no sample user "
                                                                "with private rows was found to prove isolation"))
                    else:
                        results.append(("RLS enforced", "PASS", f"{len(cases)} sample case(s): own rows readable, "
                                                                "hidden from other users/anon"))

                if not manifest.get("storage_enabled") and not manifest.get("storage_files"):
                    results.append(("storage files", "SKIP", "storage not enabled for this app"))
                else:
                    files = list_storage_files(work / "storage")
                    problems = []
                    expected_files = manifest.get("storage_files", {})
                    for rel, meta in expected_files.items():
                        if rel not in files:
                            problems.append(f"storage file {rel} missing")
                        elif files[rel]["sha256"] != meta["sha256"]:
                            problems.append(f"storage file {rel} checksum differs")
                    objs_exp = manifest.get("storage_objects")
                    objs_act = actual.get("storage_objects")
                    if objs_exp is not None:
                        if objs_act is None:
                            problems.append("storage.objects missing after restore")
                        elif sorted(map(list, objs_act)) != sorted(map(list, objs_exp)):
                            problems.append(f"storage.objects has {len(objs_act)} rows after restore, "
                                            f"{len(objs_exp)} in manifest")
                        problems += match_storage(objs_act if objs_act is not None else objs_exp, files)
                    results.append(("storage files", "FAIL" if problems else "PASS", "; ".join(problems[:8]) or
                                    f"{len(expected_files)} files, {len(objs_exp or [])} objects match"))
        except FleetError as exc:
            info.setdefault("restore_seconds", time.monotonic() - started)
            results.append(("restore environment", "FAIL", str(exc)))
    ok = all(status != "FAIL" for _, status, _ in results)
    return ok, results, info


def verify_command(args) -> int:
    require_docker()
    ok, results, info = verify_backup(Path(args.archive))
    print(f"Backup verification: {args.archive}")
    for name, status, detail in results:
        print(f"  [{status}] {name}: {detail}")
    if "restore_seconds" in info:
        print(f"  restore duration: {info['restore_seconds']:.1f}s")
    print("RESULT: PASS (backup is usable)" if ok else "RESULT: FAIL (backup is broken)")
    return 0 if ok else 2
