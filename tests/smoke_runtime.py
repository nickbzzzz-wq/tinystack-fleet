"""Opt-in integration test. Starts and destroys two brand-new disposable projects only."""
from __future__ import annotations

import argparse
import json
import secrets
import socket
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from tinystack_fleet.cli import create, read_env


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]

def request(port,path,key):
    req=urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                               headers={"apikey":key,"Authorization":"Bearer "+key})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code

def compose(d,*args, capture=False):
    return subprocess.run(["docker","compose",*args],cwd=d,check=True,text=True,
                          stdout=subprocess.PIPE if capture else None,
                          timeout=600)

def main():
    parser=argparse.ArgumentParser(__doc__)
    parser.add_argument("--template",type=Path,required=True)
    args=parser.parse_args()
    subprocess.run(["docker","info"],check=True,stdout=subprocess.DEVNULL,timeout=15)
    with tempfile.TemporaryDirectory(prefix="tinystack-smoke-") as tmp:
        root=Path(tmp)
        suffix=secrets.token_hex(4)
        a,b="smoke-a-"+suffix,"smoke-b-"+suffix
        ports=[free_port(),free_port()]
        while ports[1]==ports[0]:
            ports[1]=free_port()
        manifest=root/"manifest.json"
        manifest.write_text(json.dumps({"apps":[{"name":a,"port":ports[0]},{"name":b,"port":ports[1]}]}))
        fleet=root/"fleet"
        create(manifest,args.template,fleet)
        dirs=[fleet/a,fleet/b]
        started=[]
        try:
            for d in dirs:
                started.append(d)
                compose(d,"up","-d","--wait","--wait-timeout","360")
            keys=[read_env(d/".env")["SERVICE_ROLE_KEY"] for d in dirs]
            for i in range(2):
                assert request(ports[i],"/auth/v1/health",keys[i])==200, "Auth health failed"
                assert request(ports[i],"/rest/v1/",keys[i])==200, "REST failed"
                assert request(ports[i],"/rest/v1/",keys[1-i]) in (401,403), "Wrong-project key accepted"
            compose(dirs[0],"exec","-T","db","psql","-U","postgres","-d","postgres","-v","ON_ERROR_STOP=1","-c",
                    "CREATE TABLE public.tinystack_probe (id integer PRIMARY KEY); INSERT INTO public.tinystack_probe VALUES (1)")
            result=compose(dirs[1],"exec","-T","db","psql","-U","postgres","-d","postgres","-At","-c",
                           "SELECT to_regclass('public.tinystack_probe') IS NULL",capture=True)
            assert result.stdout.strip()=="t","Cross-project database state detected"
            print("PASS: two live stacks; API health, wrong-project credentials, and database separation")
        finally:
            for d in reversed(started):
                # Project is random, created by this test in its temporary directory.
                try:
                    compose(d,"down","--volumes","--remove-orphans")
                except (subprocess.SubprocessError,OSError):
                    print(f"WARNING: test cleanup failed for {d.name}; remove that test project manually")
if __name__=="__main__":
    main()
