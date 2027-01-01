"""Tests for fleet prefixes, the registry, adding apps, check hardening and template pinning."""
import contextlib
import io
import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

import yaml
from fleet_fixture import FleetFixture as _Base

from tinystack_fleet import cli, common
from tinystack_fleet.cli import FleetError, add_app, check_fleet, create, read_env

UPSTREAM = Path(__file__).resolve().parents[2] / "upstream-slim"


class Base(_Base):
    def make(self, dest=None, prefix=None, manifest=None):
        return create(manifest or self.manifest, self.src, dest or self.dest, prefix=prefix, allow_unpinned=True)

    def edit_compose(self, app, fn, root=None):
        p = (root or self.dest) / app / "docker-compose.yml"
        c = yaml.safe_load(p.read_text())
        fn(c)
        p.write_text(yaml.safe_dump(c))

    def set_env(self, app, key, value, root=None):
        p = (root or self.dest) / app / ".env"
        env = read_env(p)
        env[key] = value
        p.unlink()
        cli.write_env(p, env)

    def fails(self, text=None):
        with self.assertRaises(FleetError) as cm:
            check_fleet(self.dest, report_env=False)
        if text:
            self.assertIn(text, str(cm.exception))


class PrefixAndRegistry(Base):
    def test_prefix_changes_project_names(self):
        plans = self.make(prefix="shop")
        self.assertEqual([p["project"] for p in plans], ["shop-alpha", "shop-beta"])
        doc, _ = cli.load_fleet(self.dest)
        self.assertEqual(doc["prefix"], "shop")
        self.assertEqual(doc["tool_version"], cli.__version__)
        self.assertFalse(doc["template_pinned"])
        c = yaml.safe_load((self.dest / "beta" / "docker-compose.yml").read_text())
        self.assertEqual(c["name"], "shop-beta")
        self.assertEqual(c["services"]["realtime"]["container_name"], "realtime-dev.shop-beta-realtime")
        self.assertEqual(check_fleet(self.dest), 2)

    def test_bad_prefix(self):
        for bad in ["Shop", "-x", "a b", "x" * 21, "a-", ""]:
            with self.assertRaises(FleetError):
                self.make(prefix=bad)

    def test_second_fleet_same_prefix_is_rejected(self):
        self.make()
        other = self.root / "out2"
        with self.assertRaises(FleetError) as cm:
            self.make(dest=other)
        self.assertIn("already used", str(cm.exception))
        self.assertFalse(other.exists())

    def test_second_fleet_other_prefix_same_ports_is_rejected(self):
        self.make()
        with self.assertRaises(FleetError) as cm:
            self.make(dest=self.root / "out2", prefix="shop")
        self.assertIn("port 18000 is already registered", str(cm.exception))

    def test_second_fleet_other_prefix_and_ports_ok(self):
        self.make()
        m = self.root / "m2.json"
        m.write_text(json.dumps({"start_port": 19000, "apps": [{"name": "alpha"}]}))
        self.make(dest=self.root / "out2", prefix="shop", manifest=m)
        self.assertEqual(check_fleet(self.root / "out2"), 1)

    def test_busy_port_is_rejected(self):
        with mock.patch.object(cli, "port_busy", side_effect=lambda p: p == 18001):
            with self.assertRaises(FleetError) as cm:
                self.make()
        self.assertIn("port 18001 is already in use", str(cm.exception))

    def test_existing_docker_resources_are_rejected(self):
        with mock.patch.object(cli, "docker_daemon_ok", return_value=True), \
             mock.patch.object(common, "docker_names", side_effect=lambda k: ["ts-beta_db-config"] if k == "volume" else []):
            with mock.patch.object(cli, "docker_resource_conflicts", common.docker_resource_conflicts):
                with self.assertRaises(FleetError) as cm:
                    self.make()
        self.assertIn("volume names already used", str(cm.exception))

    def test_project_prefix_does_not_match_longer_project(self):
        self.assertTrue(common.belongs_to_project("ts-beta-db-1", "ts-beta"))
        self.assertTrue(common.belongs_to_project("ts-beta_db-config", "ts-beta"))
        self.assertFalse(common.belongs_to_project("ts-beta2-db-1", "ts-beta"))

    def test_add_app_keeps_old_keys(self):
        self.make(prefix="shop")
        before = {n: (self.dest / n / ".env").read_bytes() for n in ("alpha", "beta")}
        plan = add_app(self.dest, self.src, {"name": "gamma", "features": ["storage"]}, allow_unpinned=True)
        self.assertEqual(plan["project"], "shop-gamma")
        self.assertEqual(plan["port"], 18002)
        for n, data in before.items():
            self.assertEqual((self.dest / n / ".env").read_bytes(), data)
        self.assertEqual(check_fleet(self.dest), 3)
        reg = common.load_registry()
        self.assertEqual(len(next(iter(reg["fleets"].values()))["apps"]), 3)
        with self.assertRaises(FleetError):
            add_app(self.dest, self.src, {"name": "alpha"}, allow_unpinned=True)

    def test_add_app_respects_other_fleet_ports(self):
        self.make(prefix="shop")
        m = self.root / "m2.json"
        m.write_text(json.dumps({"apps": [{"name": "x", "port": 18002}]}))
        self.make(dest=self.root / "out2", prefix="other", manifest=m)
        plan = add_app(self.dest, self.src, {"name": "gamma"}, allow_unpinned=True)
        self.assertEqual(plan["port"], 18003)

    def test_registry_entry_removed_when_directory_is_gone_is_not_automatic(self):
        self.make()
        common.unregister_fleet(self.dest)
        self.assertEqual(common.load_registry()["fleets"], {})


class CheckHardening(Base):
    def setUp(self):
        super().setUp()
        self.make()

    def test_network_mode_privileged(self):
        self.edit_compose("alpha", lambda c: c["services"]["db"].update({"network_mode": "host", "privileged": True}))
        self.fails("unsupported option")

    def test_docker_sock(self):
        self.edit_compose("alpha", lambda c: c["services"]["db"]["volumes"].append("/var/run/docker.sock:/var/run/docker.sock"))
        self.fails("Docker socket")

    def test_cap_add_and_extra_hosts(self):
        self.edit_compose("alpha", lambda c: c["services"]["db"].update({"cap_add": ["ALL"]}))
        self.fails("cap_add")
        self.edit_compose("alpha", lambda c: c["services"]["db"].pop("cap_add"))
        self.edit_compose("alpha", lambda c: c["services"]["db"].update({"extra_hosts": ["x:host-gateway"]}))
        self.fails("extra_hosts")

    def test_external_network(self):
        self.edit_compose("alpha", lambda c: c.update({"networks": {"shared": {"external": True}}}))
        self.fails("top-level")

    def test_shared_network_on_service(self):
        self.edit_compose("alpha", lambda c: c["services"]["db"].update({"networks": ["shared"]}))
        self.fails("non-default network")

    def test_host_bind_mount(self):
        self.edit_compose("alpha", lambda c: c["services"]["db"]["volumes"].append("/etc:/host:ro"))
        self.fails()

    def test_duplicate_vault_key(self):
        a = read_env(self.dest / "alpha" / ".env")
        self.set_env("beta", "VAULT_ENC_KEY", a["VAULT_ENC_KEY"])
        self.fails("secret of app")

    def test_duplicate_secret_key_base(self):
        a = read_env(self.dest / "alpha" / ".env")
        self.set_env("beta", "SECRET_KEY_BASE", a["SECRET_KEY_BASE"])
        self.fails("secret of app")

    def test_other_apps_jwt_in_compose(self):
        a = read_env(self.dest / "alpha" / ".env")
        self.edit_compose("beta", lambda c: c["services"]["auth"].setdefault("environment", {}).update(
            {"GOTRUE_JWT_SECRET": a["JWT_SECRET"]}))
        self.fails("secret of app alpha")

    def test_default_s3_secret(self):
        self.set_env("beta", "S3_PROTOCOL_ACCESS_KEY_SECRET",
                     "850181e4652dd023b7a98c58ae0d2d34bd487ee0cc3254aed6eda37307425907")
        self.fails("default S3_PROTOCOL_ACCESS_KEY_SECRET")

    @unittest.skipIf(os.name != "posix", "POSIX permissions")
    def test_env_permissions(self):
        os.chmod(self.dest / "alpha" / ".env", 0o644)
        self.fails("readable by other users")

    @unittest.skipIf(os.name != "posix", "POSIX permissions")
    def test_dir_permissions(self):
        os.chmod(self.dest / "alpha", 0o755)
        self.fails("accessible to other users")

    def test_empty_apps(self):
        doc = json.loads((self.dest / "fleet.json").read_text())
        doc["apps"] = []
        (self.dest / "fleet.json").write_text(json.dumps(doc))
        self.fails("no apps")

    def test_floating_tag(self):
        self.edit_compose("alpha", lambda c: c["services"]["db"].update({"image": "postgres:latest"}))
        self.fails("floating")

    def test_published_db_port(self):
        self.edit_compose("alpha", lambda c: c["services"]["db"].update({"ports": ["127.0.0.1:5432:5432"]}))
        self.fails("published port")

    def test_shell_override_warning(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"JWT_SECRET": "x"}), contextlib.redirect_stderr(err):
            check_fleet(self.dest)
        self.assertIn("JWT_SECRET", err.getvalue())
        self.assertIn("override", err.getvalue())


class TemplatePinning(Base):
    def test_unpinned_template_rejected_by_default(self):
        with self.assertRaises(FleetError) as cm:
            create(self.manifest, self.src, self.dest)
        self.assertIn("pinned Supabase commit", str(cm.exception))

    def test_unknown_secret_key_stops_even_if_unpinned_allowed(self):
        with open(self.src / ".env.example", "a") as f:
            f.write("NEW_SERVICE_SECRET=abc\n")
        with self.assertRaises(FleetError) as cm:
            self.make()
        self.assertIn("NEW_SERVICE_SECRET", str(cm.exception))

    def test_unknown_option_in_template(self):
        self.cfg["services"]["db"]["cap_add"] = ["ALL"]
        self.save_compose()
        with self.assertRaises(FleetError):
            self.make()

    def test_floating_template_image(self):
        self.cfg["services"]["db"]["image"] = "postgres:latest"
        self.save_compose()
        with self.assertRaises(FleetError):
            self.make()

    def test_data_under_storage_subdir_not_copied(self):
        p = self.src / "volumes" / "storage" / "tenant" / "leak.txt"
        p.parent.mkdir(parents=True)
        p.write_text("NEVER COPY")
        self.make()
        self.assertFalse((self.dest / "beta" / "volumes" / "storage" / "tenant" / "leak.txt").exists())

    def test_bad_url_bracket(self):
        self.put_apps([{"name": "alpha", "public_url": "https://[bad"}])
        with self.assertRaises(FleetError):
            cli.parse_manifest(self.manifest)

    @unittest.skipUnless(UPSTREAM.is_dir(), "pinned upstream slice not available")
    def test_pinned_upstream_matches(self):
        plans = create(self.manifest, UPSTREAM, self.dest)
        self.assertEqual(len(plans), 2)
        doc, _ = cli.load_fleet(self.dest)
        self.assertTrue(doc["template_pinned"])
        self.assertEqual(doc["supabase_commit"], cli.PINNED_SUPABASE_COMMIT)
        text = (self.dest / "Caddyfile.example").read_text()
        self.assertIn("reverse_proxy 127.0.0.1:18000", text)
        self.assertNotIn("/pg/", text.split("Studio stays")[-1].split("\n")[-1])

    @unittest.skipUnless(UPSTREAM.is_dir(), "pinned upstream slice not available")
    def test_pinned_upstream_modified_rejected(self):
        src = self.root / "upstream-copy"
        shutil.copytree(UPSTREAM, src)
        with open(src / "volumes" / "db" / "roles.sql", "a") as f:
            f.write("-- modified\n")
        with self.assertRaises(FleetError) as cm:
            create(self.manifest, src, self.dest)
        self.assertIn("roles.sql", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
