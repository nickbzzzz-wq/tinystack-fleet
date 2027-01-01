# Restore drill demo

This demo uses fictional data only. Run it on a machine with Docker, after the
quick start in the README.

```sh
cat > demo.json <<'JSON'
{
  "prefix": "drill",
  "start_port": 19100,
  "apps": [{"name": "drill", "features": ["storage"]}]
}
JSON

tinystack-fleet init demo.json --template upstream/docker --output drill-out
tinystack-fleet up drill-out
python3 tests/demo_restore_drill.py drill-out drill
tinystack-fleet down drill-out --volumes --forget
```

The script:

1. Creates two fictional users through the Auth admin API.
2. Creates `public.demo_notes` with row level security: each user can read only
   their own rows, and anon cannot read the table.
3. Uploads one small text file to a `demo` storage bucket.
4. Runs `backup`, then `verify`. Expected: every check PASS, with the restore
   duration, and exit code 0.
5. Copies the backup, truncates the database dump and refreshes checksums, then
   runs `verify`. Expected: FAIL at restore, exit code 2.
6. Copies the backup, deletes a storage file and refreshes checksums, then runs
   `verify`. Expected: FAIL at storage files, exit code 2.

The script ends with a summary and exits 0 only if all three outcomes match.

The down --volumes command above deletes the test apps and their data.

## Results from a live run

This output is condensed from the run on 2027-01-01 on a separate test app.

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
