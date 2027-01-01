"""Create fresh, isolated instances from a local upstream Supabase Docker template.

Generation itself needs no Docker. Lifecycle commands (up/down/status) and
backup/verify call Docker through tinystack_fleet.common.run_docker.
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path, PurePosixPath

import yaml

from . import __version__
from .common import (
    ENV_LINE,
    NAME,
    PREFIX,
    FleetError,
    docker_daemon_ok,
    docker_resource_conflicts,
    load_registry,
    port_busy,
    read_env,
    register_fleet,
    registry_conflicts,
    warn,
    write_env,
)
from .pinned import (
    ALLOWED_SERVICE_KEYS,
    DEFAULT_MARKERS,
    KNOWN_DEFAULT_SECRETS,
    KNOWN_ENV_KEYS,
    PINNED_FILES,
    PINNED_SUPABASE_COMMIT,
    SECRET_KEYS,
)

FEATURES = {
    "realtime": {"realtime"},
    "storage": {"storage", "imgproxy"},
    "functions": {"functions"},
    "studio": {"studio", "meta"},
    "pooler": {"supavisor"},
}
REQUIRED = {"db", "auth", "rest", "api-gw"}
KNOWN = REQUIRED.union(*FEATURES.values())
DATA_DIRS = ("volumes/db/data", "volumes/storage", "volumes/snippets")
FUNCTIONS_DIR = "volumes/functions"
DEFAULT_PREFIX = "ts"
SECRET_LIKE = re.compile(r"(SECRET|PASSWORD|PASS|TOKEN|_KEY|KEY_|PRIVATE|CREDENTIAL)", re.IGNORECASE)
FLEET_FORMAT = 2


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def jwt(key: str, role: str, now: int) -> str:
    header = b64url(b'{"alg":"HS256","typ":"JWT"}')
    payload = b64url(json.dumps(dict(role=role, iss="supabase", iat=now, exp=now + 5 * 365 * 86400),
                                separators=(",", ":")).encode())
    data = f"{header}.{payload}"
    return data + "." + b64url(hmac.new(key.encode(), data.encode(), hashlib.sha256).digest())


def verify_jwt(key: str, token: str, role: str) -> bool:
    try:
        head, body, sig = token.split(".")
        expected = b64url(hmac.new(key.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest())
        decoded = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return hmac.compare_digest(sig, expected) and decoded["role"] == role and decoded["exp"] > time.time()
    except (ValueError, KeyError, TypeError):
        return False


def read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_data_path(rel: str) -> bool:
    rel = rel.strip("/")
    return any(rel == d or rel.startswith(d + "/") for d in DATA_DIRS)


# ---------------------------------------------------------------- manifest

def _url(name, field, v, default):
    if v is None:
        v = default
    if not isinstance(v, str):
        raise FleetError(f"{name}: invalid {field}")
    try:
        parsed = urllib.parse.urlsplit(v)
        host = parsed.hostname
        userinfo = parsed.username or parsed.password
    except ValueError:
        raise FleetError(f"{name}: invalid {field}") from None
    if parsed.scheme not in {"http", "https"} or not host or userinfo or parsed.query or parsed.fragment \
            or re.search(r"[\s$#'\"\\\\]", v):
        raise FleetError(f"{name}: invalid {field}")
    if parsed.scheme != "https" and host not in {"localhost", "127.0.0.1", "::1"}:
        raise FleetError(f"{name}: remote URLs must be HTTPS")
    if field == "public_url" and parsed.path not in {"", "/"}:
        raise FleetError(f"{name}: public_url requires an origin, not a path")
    return v.rstrip("/")


def check_prefix(prefix) -> str:
    if not isinstance(prefix, str) or not PREFIX.fullmatch(prefix) or prefix.endswith("-"):
        raise FleetError(f"invalid fleet prefix: {prefix!r} (lowercase letters, digits, '-', max 20)")
    return prefix


def parse_manifest(path: Path, prefix: str | None = None):
    raw = read_json(path)
    if not isinstance(raw, dict) or set(raw) - {"start_port", "apps", "prefix"}:
        raise FleetError("manifest must contain apps and optional start_port and prefix")
    prefix = check_prefix(prefix if prefix is not None else raw.get("prefix", DEFAULT_PREFIX))
    first = raw.get("start_port", 18000)
    if type(first) is not int or not 1024 <= first <= 65535:
        raise FleetError("start_port must be 1024..65535")
    apps = raw.get("apps")
    if not isinstance(apps, list) or not apps:
        raise FleetError("at least one app required")
    plans, used_names, used_ports = [], set(), set()
    for index, app in enumerate(apps):
        plans.append(plan_app(app, prefix, app.get("port", first + index) if isinstance(app, dict) else None,
                              used_names, used_ports))
    return plans


def plan_app(app, prefix, port, used_names, used_ports):
    if not isinstance(app, dict) or set(app) - {"name", "features", "port", "public_url", "site_url"}:
        raise FleetError("invalid app specification")
    name = app.get("name")
    if not isinstance(name, str) or not NAME.fullmatch(name) or name in used_names:
        raise FleetError(f"invalid or duplicate app name: {name!r}")
    if type(port) is not int or not 1024 <= port <= 65535 or port in used_ports:
        raise FleetError(f"invalid or duplicate gateway port: {port!r}")
    features = app.get("features", [])
    if not isinstance(features, list) or not all(isinstance(f, str) and f in FEATURES for f in features):
        raise FleetError(f"{name}: unknown feature")
    services = REQUIRED.union(*(FEATURES[f] for f in features))
    local = f"http://127.0.0.1:{port}"
    plan = dict(name=name, project=f"{prefix}-{name}", port=port, features=sorted(set(features)),
                services=sorted(services), public_url=_url(name, "public_url", app.get("public_url"), local),
                site_url=_url(name, "site_url", app.get("site_url"), local))
    used_names.add(name)
    used_ports.add(port)
    return plan


# ---------------------------------------------------------------- template

def safe_yaml(path: Path):
    value = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise FleetError("expected YAML mapping")
    return value


def check_source_path(root: Path, rel: str):
    p = root / rel
    for piece in (p, *p.parents):
        if piece == root:
            break
        if piece.is_symlink():
            raise FleetError(f"symlink rejected in template: {rel}")
    return p


def template_files(root: Path, cfg) -> set[str]:
    """Files the generator may copy: compose, env example and bind-mounted sources."""
    files = {"docker-compose.yml", ".env.example"}
    for s in cfg.get("services", {}).values():
        for mount in s.get("volumes", []) or []:
            if not isinstance(mount, str):
                continue
            src = mount.split(":", 1)[0]
            if not src.startswith("./"):
                continue
            rel = src[2:].rstrip("/")
            if is_data_path(rel):
                continue
            p = root / rel
            if p.is_dir():
                for item in p.rglob("*"):
                    if item.is_file() or item.is_symlink():
                        files.add(item.relative_to(root).as_posix())
            else:
                files.add(rel)
    return files


def check_template_pin(root: Path, cfg, allow_unpinned: bool) -> dict:
    problems = []
    present = template_files(root, cfg)
    for rel in sorted(present - set(PINNED_FILES)):
        if not (rel.startswith(FUNCTIONS_DIR + "/") and not (root / rel).exists()):
            problems.append(f"file not in pinned template list: {rel}")
    for rel, digest in sorted(PINNED_FILES.items()):
        p = root / rel
        if not p.exists():
            if rel in present or rel in {"docker-compose.yml", ".env.example"}:
                problems.append(f"pinned template file missing: {rel}")
            continue
        if p.is_symlink() or sha256_file(p) != digest:
            problems.append(f"pinned template file differs: {rel}")
    if problems and not allow_unpinned:
        shown = "; ".join(problems[:6]) + (" ..." if len(problems) > 6 else "")
        raise FleetError(
            f"template does not match pinned Supabase commit {PINNED_SUPABASE_COMMIT}: {shown}. "
            "Use the pinned template, or pass --allow-unpinned-template if you reviewed the differences.")
    if problems:
        warn("template differs from the pinned Supabase template; continuing because "
             "--allow-unpinned-template was given")
    fingerprint = hashlib.sha256()
    for rel in sorted(present):
        p = root / rel
        if p.is_file() and not p.is_symlink():
            fingerprint.update(rel.encode() + b"\0" + sha256_file(p).encode() + b"\n")
    return {
        "pinned": not problems,
        "supabase_commit": PINNED_SUPABASE_COMMIT if not problems else None,
        "expected_supabase_commit": PINNED_SUPABASE_COMMIT,
        "template_sha256": fingerprint.hexdigest(),
    }


def image_floating(image: str) -> bool:
    if "@sha256:" in image:
        return False
    last = image.rsplit("/", 1)[-1]
    return ":" not in last or last.endswith(":latest")


def load_template(root: Path):
    cfg = safe_yaml(check_source_path(root, "docker-compose.yml"))
    if not REQUIRED <= set(cfg.get("services", {})) or set(cfg["services"]) - KNOWN:
        raise FleetError("unsupported template: expected upstream Envoy-era service set; review before adapting")
    if set(cfg) - {"name", "services", "volumes"}:
        raise FleetError("unsupported template: unexpected top-level Compose configuration")
    for vol in cfg.get("volumes", {}).values():
        if vol not in (None, {}):
            raise FleetError("unsupported template: non-project-scoped volume")
    for n, s in cfg["services"].items():
        if not isinstance(s, dict):
            raise FleetError(f"unsupported template service: {n}")
        extra = set(s) - ALLOWED_SERVICE_KEYS
        if extra:
            raise FleetError(f"unsupported template service options in {n}: {', '.join(sorted(extra))}")
        if set(s.get("networks", {}) or {}) - {"default"}:
            raise FleetError(f"unsupported non-default network: {n}")
        if not isinstance(s.get("image"), str) or image_floating(s["image"]):
            raise FleetError(f"unpinned/invalid image in {n}")
        for mount in s.get("volumes", []) or []:
            if "docker.sock" in str(mount):
                raise FleetError(f"unsupported docker socket mount in {n}")
    example = check_source_path(root, ".env.example").read_text(encoding="utf-8")
    env = dict(m.groups() for line in example.splitlines() if (m := ENV_LINE.match(line)))
    unknown = sorted(set(env) - KNOWN_ENV_KEYS)
    if unknown:
        secret_like = [k for k in unknown if SECRET_LIKE.search(k)]
        raise FleetError("unsupported env template: unknown keys in .env.example: " + ", ".join(unknown)
                         + (" (secret-like: " + ", ".join(secret_like) + ")" if secret_like else "")
                         + "; review the new template before adapting TinyStack Fleet")
    if not {"POSTGRES_PASSWORD", "JWT_SECRET", "SERVICE_ROLE_KEY", "DASHBOARD_PASSWORD"} <= set(env) \
            or env.get("POSTGRES_HOST") != "db":
        raise FleetError("unsupported env template")
    return cfg, env


def render_compose(cfg, plan):
    c = copy.deepcopy(cfg)
    c["name"] = plan["project"]
    services = c["services"]
    for name in list(services):
        if name not in plan["services"]:
            del services[name]
    if set(plan["services"]) != set(services):
        raise FleetError("selected features missing in template")
    volumes = set()
    for name, s in services.items():
        # Compose-scoped names and networks avoid cross-project collisions.
        s.pop("container_name", None)
        if name == "realtime":
            # Realtime tenant id is derived from the hostname's first label.
            s["container_name"] = "realtime-dev." + plan["project"] + "-realtime"
            aliases = s.setdefault("networks", {}).setdefault("default", {}).setdefault("aliases", [])
            aliases.append("realtime-dev.supabase-realtime")
        deps = s.get("depends_on", {})
        if not set(deps) <= set(services):
            raise FleetError(f"{name}: selected feature has missing dependencies")
        if name == "api-gw":
            s["ports"] = [f"127.0.0.1:{plan['port']}:8000/tcp"]
        else:
            # Database/pooler are intentionally only on the Docker private network.
            s.pop("ports", None)
        for mount in s.get("volumes", []):
            if not isinstance(mount, str) or ":" not in mount:
                raise FleetError("unsupported volume syntax")
            src = mount.split(":", 1)[0]
            if src.startswith("./"):
                rel = PurePosixPath(src[2:])
                if not rel.parts or rel.parts[0] != "volumes" or ".." in rel.parts or "$" in src:
                    raise FleetError(f"unsafe bind mount: {src}")
            else:
                if src not in c.get("volumes", {}):
                    raise FleetError(f"unrecognized/non-project volume: {src}")
                volumes.add(src)
    c["volumes"] = {k: {} for k in sorted(volumes)}
    return c


def build_env(example, plan):
    env = dict(example)
    random = {
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "JWT_SECRET": secrets.token_hex(32),
        "DASHBOARD_PASSWORD": secrets.token_hex(24),
        "SECRET_KEY_BASE": base64.b64encode(secrets.token_bytes(48)).decode(),
        "REALTIME_DB_ENC_KEY": secrets.token_hex(8),
        "VAULT_ENC_KEY": secrets.token_hex(16),
        "PG_META_CRYPTO_KEY": secrets.token_hex(16),
        "LOGFLARE_PUBLIC_ACCESS_TOKEN": secrets.token_hex(24),
        "LOGFLARE_PRIVATE_ACCESS_TOKEN": secrets.token_hex(24),
        "S3_PROTOCOL_ACCESS_KEY_ID": secrets.token_hex(16),
        "S3_PROTOCOL_ACCESS_KEY_SECRET": secrets.token_hex(32),
        "MINIO_ROOT_PASSWORD": secrets.token_hex(24),
    }
    env.update(random)
    now = int(time.time())
    env.update(ANON_KEY=jwt(env["JWT_SECRET"], "anon", now),
               SERVICE_ROLE_KEY=jwt(env["JWT_SECRET"], "service_role", now))
    env.update(COMPOSE_FILE="docker-compose.yml", POSTGRES_HOST="db", POSTGRES_PORT="5432",
               SUPABASE_PUBLIC_URL=plan["public_url"], API_EXTERNAL_URL=plan["public_url"] + "/auth/v1",
               SITE_URL=plan["site_url"], API_GW_HTTP_PORT=str(plan["port"]), KONG_HTTP_PORT=str(plan["port"]),
               DASHBOARD_USERNAME="admin", STUDIO_DEFAULT_PROJECT=plan["name"], POOLER_TENANT_ID=plan["name"],
               STORAGE_TENANT_ID=plan["name"], DISABLE_SIGNUP="true", ENABLE_EMAIL_AUTOCONFIRM="false",
               ENABLE_ANONYMOUS_USERS="false", ENABLE_PHONE_SIGNUP="false", FUNCTIONS_VERIFY_JWT="true",
               JWT_KEYS="", JWT_JWKS="", SUPABASE_PUBLISHABLE_KEY="", SUPABASE_SECRET_KEY="",
               ANON_KEY_ASYMMETRIC="", SERVICE_ROLE_KEY_ASYMMETRIC="", OPENAI_API_KEY="", SMTP_PASS="")
    return env


def copy_mounts(root: Path, dest: Path, compose):
    for s in compose["services"].values():
        for mount in s.get("volumes", []):
            src = mount.split(":", 1)[0]
            if not src.startswith("./"):
                continue
            rel = src[2:].rstrip("/")
            target = dest / rel
            if target.exists():
                continue
            path = check_source_path(root, rel)
            if is_data_path(rel):
                # Never copy live database/storage/snippets data.
                target.mkdir(parents=True, exist_ok=True)
            elif path.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
            elif path.is_dir() and rel == FUNCTIONS_DIR:
                for item in path.rglob("*"):
                    if item.is_symlink() or item.name.startswith(".env"):
                        raise FleetError("unsafe functions template")
                shutil.copytree(path, target)
            elif path.is_dir():
                # Copy only template files, never nested runtime data.
                for item in path.rglob("*"):
                    if item.is_symlink():
                        raise FleetError(f"symlink rejected in template: {rel}")
                    sub = item.relative_to(root).as_posix()
                    if item.is_file() and not is_data_path(sub):
                        out = dest / sub
                        out.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(item, out)
                target.mkdir(parents=True, exist_ok=True)
            else:
                raise FleetError(f"required upstream template file missing: {rel}")


# ---------------------------------------------------------------- fleet files

def caddy_site(plan) -> str:
    host = urllib.parse.urlsplit(plan["public_url"]).hostname or ""
    if host in {"localhost", "127.0.0.1", "::1", ""}:
        host = f"{plan['name']}.example.com"
    return host


def render_caddyfile(plans) -> str:
    lines = [
        "# Example Caddy reverse proxy generated by TinyStack Fleet.",
        "# Public internet traffic reaches only the app APIs. Studio, /pg/ (direct SQL via",
        "# postgres-meta), /mcp and every other gateway route are NOT proxied.",
        "# Studio stays available on the server loopback only; open it through an SSH tunnel:",
        "#   ssh -L <port>:127.0.0.1:<port> user@server   then browse http://127.0.0.1:<port>",
        "# Replace example.com names with your domains and point DNS at this server.",
        "",
    ]
    public = ["/auth/v1/*", "/rest/v1", "/rest/v1/*", "/graphql/v1", "/graphql/v1/*",
              "/storage/v1/*", "/realtime/v1/*"]
    for p in plans:
        feats = set(p["features"])
        paths = list(public)
        if "functions" in feats:
            paths.append("/functions/v1/*")
        lines += [
            f"{caddy_site(p)} {{",
            "\t@internal path /functions/v1/_internal/*",
            "\trespond @internal 404",
            f"\t@public path {' '.join(paths)}",
            "\thandle @public {",
            f"\t\treverse_proxy 127.0.0.1:{p['port']}",
            "\t}",
            "\thandle {",
            "\t\trespond 404",
            "\t}",
            "}",
            "",
        ]
    return "\n".join(lines)


def write_project(stage: Path, source: Path, cfg, env, plan):
    d = stage / plan["name"]
    d.mkdir(mode=0o700)
    os.chmod(d, 0o700)
    composed = render_compose(cfg, plan)
    copy_mounts(source, d, composed)
    (d / "docker-compose.yml").write_text(yaml.safe_dump(composed, sort_keys=False), encoding="utf-8")
    write_env(d / ".env", build_env(env, plan))
    (d / ".gitignore").write_text(".env\n.env.*\nvolumes/db/data/\nvolumes/storage/\nvolumes/snippets/\n",
                                  encoding="utf-8")


def fleet_document(prefix, plans, pin) -> dict:
    return {
        "format": FLEET_FORMAT,
        "tool": "tinystack-fleet",
        "tool_version": __version__,
        "prefix": prefix,
        "supabase_commit": pin["supabase_commit"],
        "expected_supabase_commit": pin["expected_supabase_commit"],
        "template_pinned": pin["pinned"],
        "template_sha256": pin["template_sha256"],
        "apps": plans,
    }


def load_fleet(root: Path):
    """Return (document, apps). Accepts the 0.1 list format for reading."""
    raw = read_json(Path(root) / "fleet.json")
    if isinstance(raw, list):
        return {"format": 1, "prefix": DEFAULT_PREFIX, "apps": raw}, raw
    if not isinstance(raw, dict) or not isinstance(raw.get("apps"), list):
        raise FleetError("fleet.json is malformed")
    return raw, raw["apps"]


def preflight(directory: Path, prefix: str, plans: list[dict], *, own_projects_ok=False):
    """Check registry, host ports and existing Docker resources before writing or starting."""
    reg = load_registry()
    problems = registry_conflicts(reg, directory, prefix, plans)
    for p in plans:
        if port_busy(p["port"]) and not own_projects_ok:
            problems.append(f"port {p['port']} is already in use on this host")
    if docker_daemon_ok():
        if not own_projects_ok:
            problems += docker_resource_conflicts([p["project"] for p in plans])
    else:
        warn("Docker is not available; skipped the check for existing containers, volumes and networks")
    if problems:
        raise FleetError("pre-flight check failed: " + "; ".join(problems))


def create(manifest: Path, source: Path, dest: Path, *, prefix: str | None = None,
           allow_unpinned: bool = False, registry: bool = True):
    plans = parse_manifest(manifest, prefix)
    prefix = plans[0]["project"][: -(len(plans[0]["name"]) + 1)]
    source = source.resolve()
    dest = dest.absolute()
    if dest.exists() or dest.is_symlink():
        raise FleetError("destination exists; will not overwrite")
    cfg, env = load_template(source)
    pin = check_template_pin(source, cfg, allow_unpinned)
    if registry:
        preflight(dest, prefix, plans)
    dest.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".tinystack-", dir=dest.parent))
    try:
        for p in plans:
            write_project(stage, source, cfg, env, p)
        (stage / "fleet.json").write_text(json.dumps(fleet_document(prefix, plans, pin), indent=2) + "\n",
                                          encoding="utf-8")
        (stage / "Caddyfile.example").write_text(render_caddyfile(plans), encoding="utf-8")
        check_fleet(stage)
        if dest.exists() or dest.is_symlink():
            raise FleetError("destination appeared during preparation; refusing overwrite")
        stage.rename(dest)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    if registry:
        register_fleet(dest, prefix, plans)
    return plans


def add_app(fleet: Path, source: Path, app: dict, *, allow_unpinned: bool = False, registry: bool = True):
    """Add one project to an existing fleet without touching existing projects or keys."""
    fleet = fleet.absolute()
    doc, apps = load_fleet(fleet)
    if doc.get("format") != FLEET_FORMAT:
        raise FleetError("fleet was created by an older version; create a new fleet with this version")
    prefix = check_prefix(doc.get("prefix"))
    used_names = {a["name"] for a in apps}
    used_ports = {a["port"] for a in apps}
    port = app.get("port")
    if port is None:
        port = max(used_ports) + 1
        reg = load_registry()
        taken = {x.get("port") for f in reg["fleets"].values() for x in f.get("apps", [])}
        while port in used_ports or port in taken or port_busy(port):
            port += 1
            if port > 65535:
                raise FleetError("no free port found")
    plan = plan_app(app, prefix, port, used_names, used_ports)
    source = source.resolve()
    cfg, env = load_template(source)
    pin = check_template_pin(source, cfg, allow_unpinned)
    if pin["template_sha256"] != doc.get("template_sha256"):
        warn("template differs from the one used to create this fleet")
    if (fleet / plan["name"]).exists():
        raise FleetError(f"directory already exists: {plan['name']}")
    if registry:
        preflight(fleet, prefix, apps + [plan])
    stage = Path(tempfile.mkdtemp(prefix=".tinystack-", dir=fleet))
    try:
        write_project(stage, source, cfg, env, plan)
        (stage / plan["name"]).rename(fleet / plan["name"])
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    new_apps = apps + [plan]
    doc["apps"] = new_apps
    tmp = fleet / ".fleet.json.tmp"
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    tmp.replace(fleet / "fleet.json")
    (fleet / "Caddyfile.example").write_text(render_caddyfile(new_apps), encoding="utf-8")
    check_fleet(fleet)
    if registry:
        register_fleet(fleet, prefix, new_apps)
    return plan


# ---------------------------------------------------------------- check

def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def check_fleet(root: Path, *, report_env: bool = True) -> int:
    root = Path(root)
    doc, plans = load_fleet(root)
    if not plans:
        raise FleetError("fleet.json lists no apps")
    prefix = doc.get("prefix", DEFAULT_PREFIX)
    if doc.get("format") == FLEET_FORMAT:
        check_prefix(prefix)
        if not doc.get("tool_version"):
            raise FleetError("fleet.json does not record the tool version")
    ports, names, projects = set(), set(), set()
    seen = {k: {} for k in SECRET_KEYS}
    per_app_secrets = {}
    loaded = []
    if os.name == "posix" and _mode(root) & 0o077:
        raise FleetError(f"fleet directory is readable by other users (mode {_mode(root):04o}); run chmod 700")
    for p in plans:
        name = p["name"]
        if not NAME.fullmatch(name) or name in names or p["port"] in ports:
            raise FleetError("duplicate or invalid app identifier/port")
        if p.get("project") in projects:
            raise FleetError("duplicate compose project name")
        names.add(name); ports.add(p["port"]); projects.add(p.get("project"))
        directory = root / name
        if directory.is_symlink() or not directory.is_dir():
            raise FleetError(f"{name}: project directory missing")
        compose = safe_yaml(directory / "docker-compose.yml")
        env_path = directory / ".env"
        if env_path.is_symlink():
            raise FleetError(f"{name}: .env must not be a symlink")
        env = read_env(env_path)
        loaded.append((p, compose, env))
        per_app_secrets[name] = {env[k] for k in SECRET_KEYS if len(env.get(k, "")) >= 16}

    for p, compose, env in loaded:
        name = p["name"]
        directory = root / name
        if compose.get("name") != p["project"] or p["project"] != f"{prefix}-{name}":
            raise FleetError(f"{name}: wrong project name")
        if set(compose.get("services", {})) != set(p["services"]):
            raise FleetError(f"{name}: services mismatch")
        if set(compose) - {"name", "services", "volumes"}:
            raise FleetError(f"{name}: unexpected top-level compose keys: "
                             + ", ".join(sorted(set(compose) - {"name", "services", "volumes"})))
        for vol, spec in (compose.get("volumes") or {}).items():
            if spec not in (None, {}):
                raise FleetError(f"{name}: volume {vol} is not project-scoped")
        for svc, s in compose["services"].items():
            extra = set(s) - ALLOWED_SERVICE_KEYS
            if extra:
                raise FleetError(f"{name}: unsafe or unsupported option in {svc}: {', '.join(sorted(extra))}")
            if svc == "api-gw":
                if s.get("ports") != [f"127.0.0.1:{p['port']}:8000/tcp"]:
                    raise FleetError(f"{name}: unsafe gateway binding")
            elif s.get("ports"):
                raise FleetError(f"{name}: unexpected published port in {svc}")
            if "container_name" in s and (svc != "realtime" or
                                          s["container_name"] != "realtime-dev." + p["project"] + "-realtime"):
                raise FleetError(f"{name}: global container name")
            if set(s.get("depends_on", {})) - set(compose["services"]):
                raise FleetError(f"{name}: invalid service dependency")
            nets = s.get("networks")
            if nets is not None and (not isinstance(nets, (dict, list)) or set(nets) - {"default"}):
                raise FleetError(f"{name}: {svc} joins a non-default network")
            for mount in s.get("volumes", []) or []:
                text = mount if isinstance(mount, str) else json.dumps(mount)
                if "docker.sock" in text or "podman.sock" in text:
                    raise FleetError(f"{name}: {svc} mounts the Docker socket")
                src = text.split(":", 1)[0]
                if isinstance(mount, dict):
                    src = str(mount.get("source", ""))
                    if mount.get("type") == "bind" and not src.startswith("./"):
                        raise FleetError(f"{name}: {svc} has a host bind mount {src}")
                if src.startswith("/") or src.startswith("~") or ".." in PurePosixPath(src).parts:
                    raise FleetError(f"{name}: {svc} has a host bind mount {src}")
                if not src.startswith("./") and src not in (compose.get("volumes") or {}):
                    raise FleetError(f"{name}: {svc} uses unknown volume {src}")
            if not isinstance(s.get("image"), str) or image_floating(s["image"]):
                raise FleetError(f"{name}: floating or missing image tag in {svc}")
        if os.name == "posix":
            if _mode(directory / ".env") & 0o077:
                raise FleetError(f"{name}: .env is readable by other users "
                                 f"(mode {_mode(directory / '.env'):04o}); run chmod 600")
            if _mode(directory) & 0o077:
                raise FleetError(f"{name}: project directory is accessible to other users; run chmod 700")
        for k in SECRET_KEYS:
            val = env.get(k, "")
            if k not in env:
                continue
            minimum = 16 if k in {"REALTIME_DB_ENC_KEY", "S3_PROTOCOL_ACCESS_KEY_ID"} else 24
            if len(val) < minimum or val in KNOWN_DEFAULT_SECRETS or any(m in val.lower() for m in DEFAULT_MARKERS):
                raise FleetError(f"{name}: unsafe or default {k}")
            if val in seen[k]:
                raise FleetError(f"{name}: {k} is shared with {seen[k][val]}")
            seen[k][val] = name
        # Any secret value of another app appearing in this app's env or compose is a leak across apps.
        blob = "\n".join(_strings(compose)) + "\n" + "\n".join(env.values())
        for other, values in per_app_secrets.items():
            if other == name:
                continue
            for v in values:
                if v and v in blob:
                    raise FleetError(f"{name}: contains a secret of app {other}")
        for k, role in [("ANON_KEY", "anon"), ("SERVICE_ROLE_KEY", "service_role")]:
            if not verify_jwt(env["JWT_SECRET"], env[k], role):
                raise FleetError(f"{name}: {k} invalid")
        if env.get("POSTGRES_HOST") != "db" or env.get("POSTGRES_PORT") != "5432":
            raise FleetError(f"{name}: unexpected DB target")
        if env.get("API_GW_HTTP_PORT") not in (None, str(p["port"])):
            raise FleetError(f"{name}: API_GW_HTTP_PORT differs from fleet.json")
        if report_env:
            shadow = shell_overrides(env)
            if shadow:
                warn(f"{name}: shell variables override .env for Docker Compose: {', '.join(shadow)}. "
                     "Use 'tinystack-fleet up' which runs Compose with a clean environment.")
    return len(plans)


verify = check_fleet


def shell_overrides(env: dict) -> list[str]:
    return sorted(k for k in env if k in os.environ) + (["COMPOSE_PROJECT_NAME"] if "COMPOSE_PROJECT_NAME" in os.environ and "COMPOSE_PROJECT_NAME" not in env else [])


def summary(plans):
    for p in plans:
        print(f"{p['name']:30} {p['project']:40} 127.0.0.1:{p['port']}   {len(p['services'])} services: "
              f"{', '.join(p['services'])}")


# ---------------------------------------------------------------- CLI

def main(argv=None):
    from . import backup, runtime
    parser = argparse.ArgumentParser(prog="tinystack-fleet", description=__doc__)
    parser.add_argument("--version", action="version", version=f"tinystack-fleet {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="allocate isolated projects and gateway ports")
    plan.add_argument("manifest", type=Path)
    plan.add_argument("--prefix", help="fleet prefix for compose project names (default: manifest prefix or 'ts')")

    init = sub.add_parser("init", help="prepare fresh stacks (no containers are started)")
    init.add_argument("manifest", type=Path)
    init.add_argument("--template", type=Path, required=True)
    init.add_argument("--output", type=Path, required=True)
    init.add_argument("--prefix", help="fleet prefix for compose project names")
    init.add_argument("--allow-unpinned-template", action="store_true",
                      help="continue even if the template differs from the pinned Supabase commit")
    init.add_argument("--no-registry", action="store_true", help="do not use the server-side fleet registry")

    add = sub.add_parser("add", help="add one app to an existing fleet without changing existing keys")
    add.add_argument("directory", type=Path)
    add.add_argument("--template", type=Path, required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--features", default="", help="comma separated: realtime,storage,functions,studio,pooler")
    add.add_argument("--port", type=int)
    add.add_argument("--allow-unpinned-template", action="store_true")

    check = sub.add_parser("check", help="verify generated fleet configuration and credential separation")
    check.add_argument("directory", type=Path)

    for cmd, text in [("up", "start fleet projects"), ("down", "stop fleet projects"),
                      ("status", "show fleet project status")]:
        sp = sub.add_parser(cmd, help=text)
        sp.add_argument("directory", type=Path)
        sp.add_argument("app", nargs="?", help="only this app")
        if cmd == "up":
            sp.add_argument("--wait-timeout", type=int, default=360)
        if cmd == "down":
            sp.add_argument("--volumes", action="store_true", help="also delete this project's data volumes")
            sp.add_argument("--forget", action="store_true", help="remove the fleet from the registry")

    bk = sub.add_parser("backup", help="back up one app: database dump, storage files, manifest")
    bk.add_argument("directory", type=Path)
    bk.add_argument("app")
    bk.add_argument("--output", type=Path, help="backup directory (default: <fleet>/backups/<app>)")

    vf = sub.add_parser("verify", help="restore a backup into a temporary database and check it")
    vf.add_argument("archive", type=Path)

    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            summary(parse_manifest(args.manifest, args.prefix))
        elif args.command == "init":
            summary(create(args.manifest, args.template, args.output, prefix=args.prefix,
                           allow_unpinned=args.allow_unpinned_template, registry=not args.no_registry))
            print("Prepared fresh files only. No services started. Example proxy: Caddyfile.example")
        elif args.command == "add":
            feats = [f for f in args.features.split(",") if f]
            app = {"name": args.name, "features": feats}
            if args.port is not None:
                app["port"] = args.port
            p = add_app(args.directory, args.template, app, allow_unpinned=args.allow_unpinned_template)
            summary([p])
            print("Added one app. Existing apps and their keys were not changed.")
        elif args.command == "check":
            print(f"Configuration checks passed for {check_fleet(args.directory)} projects. No runtime tests performed.")
        elif args.command in {"up", "down", "status"}:
            return runtime.lifecycle(args)
        elif args.command == "backup":
            return backup.backup_command(args)
        elif args.command == "verify":
            return backup.verify_command(args)
    except (FleetError, OSError, KeyError, TypeError, json.JSONDecodeError, yaml.YAMLError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
