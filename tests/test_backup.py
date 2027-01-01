"""Backup/verify and lifecycle tests. Docker is always mocked; nothing is started."""
import contextlib
import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fleet_fixture import FleetFixture as _Fixture

from tinystack_fleet import backup, runtime
from tinystack_fleet.cli import FleetError, create


class FakeCompleted:
    def __init__(self, stdout=b"", stderr=b"", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"

GOOD_STATE = {
    "tables": {"auth.users": 2, "public.demo_notes": 2, "storage.objects": 1},
    "auth_users": {"count": 2, "ids": [U1, U2]},
    "rls": {
        "policies": [["public", "demo_notes", "own_notes", "PERMISSIVE", "{authenticated}", "SELECT",
                      "(owner = auth.uid())", ""]],
        "enabled_tables": [["public", "demo_notes", False]],
        "probes": [{"table": "public.demo_notes", "anon": 0,
                    "users": {U1: 1, U2: 1}}],
    },
    "storage_objects": [["demo", "hello.txt", "v1"]],
}


class BackupBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state_dir = tempfile.TemporaryDirectory()
        self.old = os.environ.get("TINYSTACK_FLEET_STATE_DIR")
        os.environ["TINYSTACK_FLEET_STATE_DIR"] = self.state_dir.name
        fx = _Fixture("runTest")
        fx.setUp()
        self.fx = fx
        self.fleet = self.root / "fleet"
        create(fx.manifest, fx.src, self.fleet, prefix="bk", allow_unpinned=True)
        self.calls = []

    def tearDown(self):
        self.fx.tearDown()
        if self.old is None:
            os.environ.pop("TINYSTACK_FLEET_STATE_DIR", None)
        else:
            os.environ["TINYSTACK_FLEET_STATE_DIR"] = self.old
        self.state_dir.cleanup()
        self.tmp.cleanup()

    def make_backup(self, state=None, storage=True):
        state = json.loads(json.dumps(state or GOOD_STATE))
        storage_dir = self.fleet / "beta" / "volumes" / "storage" / "stub" / "beta" / "demo" / "hello.txt"
        if storage:
            storage_dir.mkdir(parents=True, exist_ok=True)
            (storage_dir / "v1").write_bytes(b"fictional demo file")

        def fake_collect(target):
            s = json.loads(json.dumps(state))
            return s

        def fake_compose(directory, project, *args, stdout=None, **kw):
            self.calls.append((project, args))
            if "pg_dump" in args:
                stdout.write(b"PGDMP fictional dump bytes")
            if "pg_dumpall" in args:
                stdout.write(b"CREATE ROLE supabase_functions_admin;")
            return FakeCompleted()

        out = io.StringIO()
        args = mock.Mock(directory=self.fleet, app="beta", output=self.root / "backups")
        with mock.patch.object(backup, "require_docker"), \
             mock.patch.object(backup, "collect_state", side_effect=fake_collect), \
             mock.patch.object(backup, "rls_probes", side_effect=lambda t, s: s["rls"]["probes"]), \
             mock.patch.object(backup, "compose", side_effect=fake_compose), \
             contextlib.redirect_stdout(out):
            self.assertEqual(backup.backup_command(args), 0)
        archives = sorted((self.root / "backups").glob("*.tar.gz"))
        self.backup_output = out.getvalue()
        return archives[-1]


class FakePostgres:
    instances = []

    def __init__(self, image, password):
        self.image = image
        self.cleaned = False
        self.name = "fake-verify"
        FakePostgres.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cleaned = True
        return False


def rewrite_archive(src: Path, dst: Path, mutate):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        with tarfile.open(src) as tar:
            tar.extractall(work, filter="data")
        mutate(work)
        with tarfile.open(dst, "w:gz") as tar:
            for item in sorted(work.rglob("*")):
                if item.is_file():
                    tar.add(item, arcname=item.relative_to(work).as_posix())


def refresh_checksums(work: Path):
    m = json.loads((work / "manifest.json").read_text())
    sums = {}
    for rel in list(m["checksums"]):
        p = work / rel
        if p.is_file():
            sums[rel] = backup.sha256_file(p)
    for p in (work / "storage").rglob("*") if (work / "storage").is_dir() else []:
        if p.is_file():
            sums[p.relative_to(work).as_posix()] = backup.sha256_file(p)
    m["checksums"] = sums
    (work / "manifest.json").write_text(json.dumps(m))


class BackupTests(BackupBase):
    def test_backup_contents_and_no_secrets(self):
        archive = self.make_backup()
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
        with tarfile.open(archive) as tar:
            names = tar.getnames()
            manifest = json.loads(tar.extractfile("manifest.json").read())
        self.assertIn("database.dump", names)
        self.assertTrue(any(n.startswith("storage/") for n in names))
        self.assertIn("database.dump", manifest["checksums"])
        env = (self.fleet / "beta" / ".env").read_text()
        secrets_ = [l.split("=", 1)[1] for l in env.splitlines()
                    if l.split("=", 1)[0] in ("POSTGRES_PASSWORD", "JWT_SECRET", "SERVICE_ROLE_KEY")]
        blob = json.dumps(manifest) + self.backup_output
        with tarfile.open(archive) as tar:
            for m in tar.getmembers():
                if m.isfile():
                    blob += tar.extractfile(m).read().decode("latin1")
        for s in secrets_:
            self.assertNotIn(s, blob)
        dump_call = [c for c in self.calls if "pg_dump" in c[1]][0]
        self.assertEqual(dump_call[0], "bk-beta")

    def run_verify(self, archive, state=None, restore_ok=True, factory=FakePostgres):
        state = json.loads(json.dumps(state or GOOD_STATE))
        with mock.patch.object(backup, "restore_dump", return_value=(restore_ok, "boom" if not restore_ok else "")), \
             mock.patch.object(backup, "collect_state", side_effect=lambda t: json.loads(json.dumps(state))), \
             mock.patch.object(backup, "rls_probes", side_effect=lambda t, s: s["rls"]["probes"]):
            return backup.verify_backup(archive, temp_factory=factory)

    def statuses(self, results):
        return {name: status for name, status, _ in results}

    def test_verify_pass(self):
        archive = self.make_backup()
        ok, results, info = self.run_verify(archive)
        self.assertTrue(ok, results)
        st = self.statuses(results)
        for check in ("checksums", "restore", "table row counts", "auth users", "RLS policies",
                      "RLS enforced", "storage files"):
            self.assertEqual(st[check], "PASS", (check, results))
        self.assertIn("restore_seconds", info)
        self.assertTrue(FakePostgres.instances[-1].cleaned)

    def test_truncated_dump_fails_checksum(self):
        archive = self.make_backup()
        broken = self.root / "broken.tar.gz"
        rewrite_archive(archive, broken, lambda w: (w / "database.dump").write_bytes(b"PGDMP"))
        ok, results, _ = self.run_verify(broken)
        self.assertFalse(ok)
        self.assertEqual(self.statuses(results)["checksums"], "FAIL")

    def test_truncated_dump_with_fixed_checksum_fails_restore(self):
        archive = self.make_backup()
        broken = self.root / "broken2.tar.gz"

        def mutate(w):
            (w / "database.dump").write_bytes(b"PGDMP")
            refresh_checksums(w)
        rewrite_archive(archive, broken, mutate)
        ok, results, _ = self.run_verify(broken, restore_ok=False)
        self.assertFalse(ok)
        st = self.statuses(results)
        self.assertEqual(st["checksums"], "PASS")
        self.assertEqual(st["restore"], "FAIL")

    def test_deleted_storage_file_fails(self):
        archive = self.make_backup()
        broken = self.root / "nostorage.tar.gz"

        def mutate(w):
            for p in (w / "storage").rglob("v1"):
                p.unlink()
            refresh_checksums(w)
        rewrite_archive(archive, broken, mutate)
        ok, results, _ = self.run_verify(broken)
        self.assertFalse(ok)
        detail = [d for n, s, d in results if n == "storage files"][0]
        self.assertEqual(self.statuses(results)["storage files"], "FAIL")
        self.assertIn("no file", detail)

    def test_row_count_mismatch_fails(self):
        archive = self.make_backup()
        state = json.loads(json.dumps(GOOD_STATE))
        state["tables"]["public.demo_notes"] = 1
        ok, results, _ = self.run_verify(archive, state=state)
        self.assertFalse(ok)
        self.assertEqual(self.statuses(results)["table row counts"], "FAIL")

    def test_missing_auth_users_fails(self):
        archive = self.make_backup()
        state = json.loads(json.dumps(GOOD_STATE))
        state["auth_users"] = None
        ok, results, _ = self.run_verify(archive, state=state)
        self.assertFalse(ok)
        self.assertEqual(self.statuses(results)["auth users"], "FAIL")

    def test_missing_policy_fails(self):
        archive = self.make_backup()
        state = json.loads(json.dumps(GOOD_STATE))
        state["rls"]["policies"] = []
        ok, results, _ = self.run_verify(archive, state=state)
        self.assertFalse(ok)
        self.assertEqual(self.statuses(results)["RLS policies"], "FAIL")

    def test_rls_leak_to_other_user_fails(self):
        archive = self.make_backup()
        state = json.loads(json.dumps(GOOD_STATE))
        # policy lost: every user and anon now sees both rows
        state["rls"]["probes"] = [{"table": "public.demo_notes", "anon": 2, "users": {U1: 2, U2: 2}}]
        ok, results, _ = self.run_verify(archive, state=state)
        self.assertFalse(ok)
        self.assertEqual(self.statuses(results)["RLS enforced"], "FAIL")

    def test_owner_cannot_read_fails(self):
        archive = self.make_backup()
        state = json.loads(json.dumps(GOOD_STATE))
        state["rls"]["probes"] = [{"table": "public.demo_notes", "anon": 0, "users": {U1: 0, U2: 0}}]
        ok, results, _ = self.run_verify(archive, state=state)
        self.assertFalse(ok)
        self.assertEqual(self.statuses(results)["RLS enforced"], "FAIL")

    def test_cleanup_on_restore_error(self):
        archive = self.make_backup()
        FakePostgres.instances.clear()

        class Exploding(FakePostgres):
            def __enter__(self):
                raise FleetError("cannot start")
        ok, results, _ = self.run_verify(archive, factory=Exploding)
        self.assertFalse(ok)
        self.assertEqual(self.statuses(results)["restore environment"], "FAIL")

    def test_cleanup_when_checks_raise(self):
        archive = self.make_backup()
        FakePostgres.instances.clear()
        with mock.patch.object(backup, "restore_dump", side_effect=FleetError("exec failed")):
            ok, results, _ = backup.verify_backup(archive, temp_factory=FakePostgres)
        self.assertFalse(ok)
        self.assertTrue(FakePostgres.instances[-1].cleaned)

    def test_corrupt_archive(self):
        bad = self.root / "bad.tar.gz"
        bad.write_bytes(b"not a tar")
        ok, results, _ = backup.verify_backup(bad)
        self.assertFalse(ok)
        self.assertEqual(results[0][1], "FAIL")

    def test_isolation_cases(self):
        probes = [{"table": "public.t", "anon": 0, "users": {U1: 1, U2: 1}}]
        self.assertEqual(len(backup.isolation_cases(probes)), 2)
        shared = [{"table": "public.t", "anon": 2, "users": {U1: 2, U2: 2}}]
        self.assertEqual(backup.isolation_cases(shared), [])

    def test_match_storage(self):
        files = {"stub/beta/demo/hello.txt/v1": {"sha256": "x", "size": 1}}
        self.assertEqual(backup.match_storage([["demo", "hello.txt", "v1"]], files), [])
        self.assertTrue(backup.match_storage([["demo", "missing.txt", "v1"]], files))

    def test_temp_postgres_uses_internal_network_no_ports_and_cleans_up(self):
        calls = []

        def fake_run(args, **kw):
            calls.append(args)
            return FakeCompleted(stdout=b"ok")
        with mock.patch.object(backup, "run_docker", side_effect=fake_run), \
             mock.patch.object(backup.time, "sleep"), self.assertRaises(RuntimeError):
            with backup.TempPostgres("supabase/postgres:17.6.1.136", "pw"):
                raise RuntimeError("x")
        run = [c for c in calls if c[0] == "run"][0]
        self.assertNotIn("-p", run)
        self.assertNotIn("--publish", run)
        self.assertIn("--network", run)
        self.assertTrue(any(c[:3] == ["network", "create", "--internal"] for c in calls))
        self.assertTrue(any(c[:2] == ["rm", "-f"] for c in calls))
        self.assertTrue(any(c[:2] == ["network", "rm"] for c in calls))
        self.assertFalse(any("pw" in " ".join(c) for c in calls))


class LifecycleTests(BackupBase):
    def test_clean_environment_drops_overrides(self):
        env = runtime.clean_environment({"PATH": "/bin", "JWT_SECRET": "leak", "COMPOSE_PROJECT_NAME": "x",
                                         "POSTGRES_PASSWORD": "leak", "DOCKER_HOST": "unix:///x"})
        self.assertNotIn("JWT_SECRET", env)
        self.assertNotIn("COMPOSE_PROJECT_NAME", env)
        self.assertNotIn("POSTGRES_PASSWORD", env)
        self.assertEqual(env["DOCKER_HOST"], "unix:///x")

    def test_compose_args_explicit(self):
        d = self.fleet / "alpha"
        args = runtime.compose_args(d, "bk-alpha", "ps")
        self.assertEqual(args[:3], ["compose", "--project-name", "bk-alpha"])
        self.assertIn("--env-file", args)
        self.assertIn("-f", args)
        self.assertEqual(args[-1], "ps")

    def run_cli(self, argv, labelled=None, busy=False):
        labelled = labelled or {}

        def fake_labelled(kind):
            return labelled.get(kind, [])
        out, err = io.StringIO(), io.StringIO()
        calls = []

        def fake_compose(directory, project, *a, **kw):
            calls.append((project, a, kw))
            return FakeCompleted(stdout=b"db\trunning\thealthy\n")
        with mock.patch.object(runtime, "require_docker"), \
             mock.patch.object(runtime, "_labelled", side_effect=fake_labelled), \
             mock.patch.object(runtime, "port_busy", return_value=busy), \
             mock.patch.object(runtime, "compose", side_effect=fake_compose), \
             mock.patch.object(runtime, "check_fleet", side_effect=lambda root: 2), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = runtime.lifecycle(mock.Mock(**argv))
        return code, out.getvalue(), calls

    def test_up_starts_each_project_with_its_name(self):
        code, out, calls = self.run_cli(dict(command="up", directory=self.fleet, app=None, wait_timeout=60))
        self.assertEqual(code, 0)
        self.assertEqual([c[0] for c in calls], ["bk-alpha", "bk-beta"])
        self.assertEqual(calls[0][1][:2], ("up", "-d"))

    def test_up_rejects_foreign_container(self):
        foreign = {"container": [("other-db-1", "bk-alpha", "/somewhere/else")]}
        with self.assertRaises(FleetError) as cm:
            self.run_cli(dict(command="up", directory=self.fleet, app=None, wait_timeout=60), labelled=foreign)
        self.assertIn("collides", str(cm.exception))

    def test_up_allows_own_leftover_volumes(self):
        own = str((self.fleet / "alpha").resolve())
        labelled = {"volume": [("bk-alpha_db-config", "bk-alpha", own)]}
        code, _, calls = self.run_cli(dict(command="up", directory=self.fleet, app="alpha", wait_timeout=60),
                                      labelled=labelled, busy=False)
        self.assertEqual(code, 0)

    def test_up_rejects_busy_port(self):
        with self.assertRaises(FleetError) as cm:
            self.run_cli(dict(command="up", directory=self.fleet, app="alpha", wait_timeout=60), busy=True)
        self.assertIn("already in use", str(cm.exception))

    def test_down_and_status(self):
        code, _, calls = self.run_cli(dict(command="down", directory=self.fleet, app="beta", volumes=False, forget=False))
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][0], "bk-beta")
        self.assertNotIn("--volumes", calls[0][1])
        code, out, _ = self.run_cli(dict(command="status", directory=self.fleet, app=None))
        self.assertEqual(code, 0)
        self.assertIn("db  running  healthy", out)


class RestoreFixesTests(BackupBase):
    def test_backup_contains_roles_listed_in_checksums(self):
        archive = self.make_backup()
        with tarfile.open(archive) as tar:
            self.assertIn("roles.sql", tar.getnames())
            roles = tar.extractfile("roles.sql").read()
            manifest = json.loads(tar.extractfile("manifest.json").read())
        self.assertEqual(roles, b"CREATE ROLE supabase_functions_admin;")
        self.assertIn("roles.sql", manifest["checksums"])
        self.assertEqual(manifest["checksums"]["roles.sql"], hashlib.sha256(roles).hexdigest())
        project, args = next(c for c in self.calls if "pg_dumpall" in c[1])
        self.assertEqual(project, "bk-beta")
        self.assertIn("--roles-only", args)
        self.assertIn("--no-role-passwords", args)

    def test_restore_roles_before_dump_as_supabase_admin(self):
        dump = self.root / "database.dump"
        roles = self.root / "roles.sql"
        dump.write_bytes(b"PGDMP fictional dump bytes")
        roles.write_bytes(b"CREATE ROLE supabase_functions_admin;")
        calls = []

        def fake_run(args, **kw):
            calls.append((list(args), kw))
            return FakeCompleted()

        pg = FakePostgres("supabase/postgres:17.6.1.136", "unused")
        with mock.patch.object(backup, "run_docker", side_effect=fake_run):
            ok, _ = backup.restore_dump(pg, dump, roles)
        self.assertTrue(ok)
        self.assertEqual(backup.RESTORE_USER, "supabase_admin")
        role_index = next(i for i, (a, kw) in enumerate(calls)
                          if "psql" in a and kw.get("input_bytes") == roles.read_bytes())
        restore_index = next(i for i, (a, kw) in enumerate(calls) if "pg_restore" in a)
        self.assertLess(role_index, restore_index)
        for args, _ in calls:
            self.assertEqual(args[args.index("-U") + 1], "supabase_admin")
        self.assertIn("ON_ERROR_STOP=0", calls[role_index][0])

    def test_policies_sql_pins_search_path(self):
        sql = backup.POLICIES_SQL.strip()
        self.assertTrue(sql.startswith("SET search_path TO pg_catalog;"))
        self.assertLess(sql.index("SET search_path"), sql.index("FROM pg_policies"))

    def test_restored_database_queries_use_supabase_admin(self):
        users = []

        def fake_run(args, **kw):
            users.append(args[args.index("-U") + 1])
            return FakeCompleted(stdout=b"[]")

        with mock.patch.object(backup, "run_docker", side_effect=fake_run):
            backup.SqlTarget("exec", container="fake-verify", database=backup.VERIFY_DB).psql(backup.POLICIES_SQL)
        self.assertEqual(users, ["supabase_admin"])


if __name__ == "__main__":
    unittest.main()
