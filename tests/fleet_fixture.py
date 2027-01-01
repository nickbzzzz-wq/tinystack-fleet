import json
import os
import tempfile
import unittest
from pathlib import Path

import yaml


class FleetFixture(unittest.TestCase):
    def runTest(self): pass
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

