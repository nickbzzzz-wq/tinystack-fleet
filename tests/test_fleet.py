import json
import os
import tempfile
import unittest
from pathlib import Path

import yaml

from tinystack_fleet.cli import (
    FleetError,
    create,
    load_template,
    parse_manifest,
    read_env,
    verify,
    verify_jwt,
    write_env,
)


class FleetTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.state=tempfile.TemporaryDirectory()
        self.old_state=os.environ.get("TINYSTACK_FLEET_STATE_DIR")
        os.environ["TINYSTACK_FLEET_STATE_DIR"]=self.state.name
        self.root=Path(self.tmp.name)
        self.src=self.root/"template"
        self.src.mkdir()
        services={
          "db": {"image":"postgres:17", "container_name":"supabase-db",
                 "volumes":["./volumes/db/init.sql:/docker-entrypoint-initdb.d/init.sql:ro",
                            "./volumes/db/data:/var/lib/postgresql/data", "db-config:/config"]},
          "api-gw":{"image":"envoy:test","container_name":"supabase-envoy",
                    "ports":["8000:8000"],"networks":{"default":{"aliases":["kong","envoy"]}},
                    "volumes":["./volumes/api/config.yaml:/config:ro"]},
          "auth":{"image":"supabase/gotrue:test","depends_on":{"db":{"condition":"service_healthy"}}},
          "rest":{"image":"postgrest/test:test","depends_on":["db"]},
          "realtime":{"image":"supabase/realtime:test","container_name":"realtime-dev.supabase-realtime",
                      "depends_on":["db"]},
          "storage":{"image":"supabase/storage:test","depends_on":["db","imgproxy"],
                     "volumes":["./volumes/storage:/data"]},
          "imgproxy":{"image":"imgproxy:test","volumes":["./volumes/storage:/data"]},
          "studio":{"image":"supabase/studio:test",
                    "volumes":["./volumes/snippets:/snippets","./volumes/functions:/functions"]},
          "meta":{"image":"supabase/meta:test","depends_on":["db"]},
          "functions":{"image":"supabase/functions:test","volumes":["./volumes/functions:/functions","deno-cache:/cache"]},
          "supavisor":{"image":"supabase/supavisor:test","ports":["5432:5432","6543:6543"],"depends_on":["db"]}
        }
        self.cfg={"name":"supabase","services":services,"volumes":{"db-config":None,"deno-cache":None}}
        self.save_compose()
        for rel,data in [("volumes/db/init.sql","SELECT 1;"),("volumes/db/data/secret","NEVER COPY"),
                         ("volumes/api/config.yaml","fixture"),("volumes/functions/main/index.ts","// example"),
                         ("volumes/storage/private.jpg","NEVER COPY"),("volumes/snippets/private.sql","NEVER COPY")]:
            p=self.src/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(data)
        (self.src/".env.example").write_text("POSTGRES_HOST=db\nPOSTGRES_PASSWORD=placeholder\nJWT_SECRET=placeholder\nSERVICE_ROLE_KEY=placeholder\nDASHBOARD_PASSWORD=placeholder\n")
        (self.src/".env").write_text("NEVER COPY")
        self.manifest=self.root/"manifest.json"
        self.dest=self.root/"out"
        self.put_apps([{"name":"alpha"},{"name":"beta","features":["storage","realtime","studio","functions","pooler"]}])

    def tearDown(self):
        if self.old_state is None:
            os.environ.pop("TINYSTACK_FLEET_STATE_DIR",None)
        else:
            os.environ["TINYSTACK_FLEET_STATE_DIR"]=self.old_state
        self.state.cleanup()
        self.tmp.cleanup()

    def put_apps(self,apps):
        self.manifest.write_text(json.dumps({"apps":apps}))

    def save_compose(self):
        (self.src/"docker-compose.yml").write_text(yaml.safe_dump(self.cfg))

    def test_plan(self):
        a,b=parse_manifest(self.manifest)
        self.assertEqual(len(a["services"]),4)
        self.assertEqual(len(b["services"]),11)
        self.assertNotEqual(a["port"],b["port"])

    def test_create_isolation_and_secrets(self):
        create(self.manifest,self.src,self.dest,allow_unpinned=True)
        self.assertEqual(verify(self.dest),2)
        a,b=[read_env(self.dest/n/".env") for n in ["alpha","beta"]]
        self.assertNotEqual(a["JWT_SECRET"],b["JWT_SECRET"])
        self.assertNotEqual(a["POSTGRES_PASSWORD"],b["POSTGRES_PASSWORD"])
        self.assertTrue(verify_jwt(a["JWT_SECRET"],a["SERVICE_ROLE_KEY"],"service_role"))
        self.assertFalse(verify_jwt(a["JWT_SECRET"],b["SERVICE_ROLE_KEY"],"service_role"))
        self.assertNotIn("NEVER COPY",(self.dest/"alpha"/".env").read_text())
        if os.name=="posix":
            self.assertEqual((self.dest/"alpha"/".env").stat().st_mode & 0o777,0o600)
        for rel in ["alpha/volumes/db/data/secret","beta/volumes/storage/private.jpg","beta/volumes/snippets/private.sql"]:
            self.assertFalse((self.dest/rel).exists())

    def test_port_binding_and_realtime(self):
        create(self.manifest,self.src,self.dest,allow_unpinned=True)
        a,b=[yaml.safe_load((self.dest/n/"docker-compose.yml").read_text()) for n in ["alpha","beta"]]
        self.assertEqual(a["services"]["api-gw"]["ports"],["127.0.0.1:18000:8000/tcp"])
        self.assertNotIn("ports",b["services"]["supavisor"])
        self.assertIn("realtime-dev.supabase-realtime",b["services"]["realtime"]["networks"]["default"]["aliases"])
        self.assertEqual(b["services"]["realtime"]["container_name"],"realtime-dev.ts-beta-realtime")
        self.assertNotIn("container_name",b["services"]["db"])
        self.assertNotIn("deno-cache",a["volumes"])

    def test_invalid_names(self):
        for invalid in ["../foo","a/b","Upper","a b","", "a"*31]:
            self.put_apps([{"name":invalid}])
            with self.assertRaises(FleetError): parse_manifest(self.manifest)

    def test_duplicate_name(self):
        self.put_apps([{"name":"alpha"},{"name":"alpha"}])
        with self.assertRaises(FleetError):parse_manifest(self.manifest)

    def test_duplicate_port(self):
        self.put_apps([{"name":"a","port":18001},{"name":"b","port":18001}])
        with self.assertRaises(FleetError):parse_manifest(self.manifest)

    def test_bad_urls(self):
        for url in ["http://example.com","https://example.com/path","https://evil.com?token=x","https://x\ny","https://u:p@example.com"]:
            self.put_apps([{"name":"alpha","public_url":url}])
            with self.assertRaises(FleetError):parse_manifest(self.manifest)

    def test_unknown_feature(self):
        self.put_apps([{"name":"alpha","features":["invalid"]}])
        with self.assertRaises(FleetError):parse_manifest(self.manifest)

    def test_no_overwrite(self):
        self.dest.mkdir();(self.dest/"keep").write_text("keep")
        with self.assertRaises(FleetError):create(self.manifest,self.src,self.dest,allow_unpinned=True)
        self.assertEqual((self.dest/"keep").read_text(),"keep")

    def test_mount_escape(self):
        self.cfg["services"]["db"]["volumes"].append("/etc/passwd:/host")
        self.save_compose()
        with self.assertRaises(FleetError):create(self.manifest,self.src,self.dest,allow_unpinned=True)
        self.assertFalse(self.dest.exists())

    def test_symlink_is_rejected(self):
        p=self.src/"volumes/db/init.sql"
        p.unlink();p.symlink_to(self.src/".env")
        with self.assertRaises(FleetError):create(self.manifest,self.src,self.dest,allow_unpinned=True)
        self.assertFalse(self.dest.exists())

    def test_unknown_service(self):
        self.cfg["services"]["unexpected"]={"image":"something:v1"}
        self.save_compose()
        with self.assertRaises(FleetError):load_template(self.src)

    def test_missing_dependency(self):
        self.cfg["services"]["auth"]["depends_on"]=["realtime"]
        self.save_compose()
        with self.assertRaises(FleetError):create(self.manifest,self.src,self.dest,allow_unpinned=True)

    def test_public_port_tamper(self):
        create(self.manifest,self.src,self.dest,allow_unpinned=True)
        p=self.dest/"alpha/docker-compose.yml"
        c=yaml.safe_load(p.read_text())
        c["services"]["api-gw"]["ports"]=["0.0.0.0:18000:8000"]
        p.write_text(yaml.safe_dump(c))
        with self.assertRaises(FleetError):verify(self.dest)

    def test_shared_credentials_tamper(self):
        create(self.manifest,self.src,self.dest,allow_unpinned=True)
        a=read_env(self.dest/"alpha/.env")
        b=self.dest/"beta/.env"
        env=read_env(b);env["POSTGRES_PASSWORD"]=a["POSTGRES_PASSWORD"]
        b.unlink();write_env(b,env)
        with self.assertRaises(FleetError):verify(self.dest)

if __name__=="__main__":
    unittest.main()
