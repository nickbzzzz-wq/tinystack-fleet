#!/usr/bin/env python3
"""Reproducible restore drill with fictional data only. Requires Docker.

Seeds two test users, a table with an RLS policy and one storage file in a
running app, takes a backup, verifies it (expected PASS), then makes two
damaged copies of the backup (truncated dump, deleted storage file) and
verifies them (expected FAIL with clear reasons).

Usage:
  python3 tests/demo_restore_drill.py FLEET_DIR APP [--keep]
"""
from __future__ import annotations

import argparse
import json
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tinystack_fleet import backup
from tinystack_fleet.cli import load_fleet
from tinystack_fleet.common import FleetError, read_env
from tinystack_fleet.runtime import compose, project_dir

USERS = [("demo-alice@example.com", "demo-password-alice-1"),
         ("demo-bob@example.com", "demo-password-bob-2")]
FILE_BODY = b"fictional demo file for the restore drill\n"


def api(port, method, path, key, body=None, content_type="application/json"):
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                 headers={"apikey": key, "Authorization": "Bearer " + key,
                                          "Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def psql(directory, project, sql):
    res = compose(directory, project, "exec", "-T", "db", "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1",
                  "-U", "postgres", "-d", "postgres", "-At", "-c", sql, timeout=120)
    return (res.stdout or b"").decode().strip()


def seed(directory, project, port, service_key):
    ids = []
    for email, password in USERS:
        status, body = api(port, "POST", "/auth/v1/admin/users", service_key,
                           {"email": email, "password": password, "email_confirm": True})
        if status in (200, 201):
            ids.append(json.loads(body)["id"])
        else:
            found = psql(directory, project,
                         f"SELECT id FROM auth.users WHERE email = '{email}'")
            if not found:
                raise FleetError(f"could not create demo user (HTTP {status})")
            ids.append(found.splitlines()[0])
    alice, bob = ids
    psql(directory, project, f"""
CREATE TABLE IF NOT EXISTS public.demo_notes (
  id bigserial PRIMARY KEY,
  owner uuid NOT NULL REFERENCES auth.users(id),
  body text NOT NULL
);
ALTER TABLE public.demo_notes ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS demo_notes_owner ON public.demo_notes;
CREATE POLICY demo_notes_owner ON public.demo_notes FOR SELECT TO authenticated
  USING (owner = (SELECT auth.uid()));
GRANT SELECT ON public.demo_notes TO authenticated;
REVOKE ALL ON public.demo_notes FROM anon;
DELETE FROM public.demo_notes;
INSERT INTO public.demo_notes (owner, body) VALUES
  ('{alice}', 'alice fictional note'), ('{bob}', 'bob fictional note');
""")
    status, _ = api(port, "POST", "/storage/v1/bucket", service_key, {"id": "demo", "name": "demo", "public": False})
    if status not in (200, 201, 400, 409):
        raise FleetError(f"could not create demo bucket (HTTP {status})")
    status, body = api(port, "POST", "/storage/v1/object/demo/hello.txt", service_key, FILE_BODY, "text/plain")
    if status == 400 and b"exist" in body.lower():
        status, body = api(port, "PUT", "/storage/v1/object/demo/hello.txt", service_key, FILE_BODY, "text/plain")
    if status not in (200, 201):
        raise FleetError(f"could not upload demo storage file (HTTP {status})")
    print("Seeded 2 fictional users, 2 rows with an RLS policy, 1 storage file.")
    return ids


def rewrite(src: Path, dst: Path, mutate):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        with tarfile.open(src) as tar:
            backup.safe_extract(src, work)
        mutate(work)
        manifest = json.loads((work / "manifest.json").read_text())
        sums = {}
        for p in sorted(work.rglob("*")):
            rel = p.relative_to(work).as_posix()
            if p.is_file() and rel != "manifest.json":
                sums[rel] = backup.sha256_file(p)
        manifest["checksums"] = sums
        (work / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        with tarfile.open(dst, "w:gz") as tar:
            for p in sorted(work.rglob("*")):
                if p.is_file():
                    tar.add(p, arcname=p.relative_to(work).as_posix())


def run_verify(archive: Path) -> int:
    print(f"\n=== verify {archive.name} ===")
    return backup.verify_command(argparse.Namespace(archive=archive))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fleet", type=Path)
    parser.add_argument("app")
    args = parser.parse_args()
    _, apps = load_fleet(args.fleet)
    app = next((a for a in apps if a["name"] == args.app), None)
    if app is None:
        raise FleetError(f"unknown app: {args.app}")
    if "storage" not in app["services"]:
        raise FleetError("the demo needs an app with the storage feature")
    directory = project_dir(args.fleet, app["name"])
    env = read_env(directory / ".env")
    seed(directory, app["project"], app["port"], env["SERVICE_ROLE_KEY"])

    out = args.fleet / "backups" / app["name"]
    before = set(out.glob("*.tar.gz")) if out.exists() else set()
    backup.backup_command(argparse.Namespace(directory=args.fleet, app=app["name"], output=out))
    archive = sorted(set(out.glob("*.tar.gz")) - before)[-1]

    results = {}
    results["original"] = run_verify(archive)

    truncated = out / "demo-truncated-dump.tar.gz"
    rewrite(archive, truncated, lambda w: (w / "database.dump").write_bytes((w / "database.dump").read_bytes()[:1024]))
    results["truncated dump"] = run_verify(truncated)

    nofile = out / "demo-deleted-storage-file.tar.gz"

    def drop_file(w):
        files = [p for p in (w / "storage").rglob("*") if p.is_file()]
        if not files:
            raise FleetError("backup has no storage files; was the upload stored on disk?")
        files[0].unlink()
    rewrite(archive, nofile, drop_file)
    results["deleted storage file"] = run_verify(nofile)

    print("\n=== demo summary ===")
    expected = {"original": 0, "truncated dump": 2, "deleted storage file": 2}
    ok = True
    for name, code in results.items():
        good = code == expected[name]
        ok &= good
        print(f"  {'OK  ' if good else 'BAD '} {name}: verify exit code {code}, expected {expected[name]}")
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except FleetError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
