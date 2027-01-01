"""Shared helpers: errors, env files, the server-side fleet registry, Docker wrappers.

Docker is only ever invoked through :func:run_docker, which tests replace with a mock.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows without WSL
    fcntl = None


class FleetError(ValueError):
    pass


ENV_LINE = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")
NAME = re.compile(r"^[a-z][a-z0-9-]{0,29}$")
PREFIX = re.compile(r"^[a-z][a-z0-9-]{0,19}$")


def read_env(path):
    return dict(m.groups() for line in Path(path).read_text(encoding="utf-8").splitlines()
                if (m := ENV_LINE.match(line)))


def write_env(path: Path, env):
    # A fresh file with mode 0600. On Windows ACLs must be checked separately.
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as f:
        for key, val in env.items():
            if "\n" in val or "\r" in val:
                raise FleetError("multi-line env value not supported")
            f.write(f"{key}={val}\n")


def warn(message: str):
    print(f"Warning: {message}", file=sys.stderr)


# ---------------------------------------------------------------- registry

def state_dir() -> Path:
    """Server-side state directory holding the registry of all fleets."""
    override = os.environ.get("TINYSTACK_FLEET_STATE_DIR")
    if override:
        return Path(override)
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "tinystack-fleet"


def registry_path() -> Path:
    return state_dir() / "registry.json"


@contextlib.contextmanager
def registry_lock():
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(d, 0o700)
    lock = open(d / "registry.lock", "a+")
    try:
        if fcntl is not None:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if fcntl is not None:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()


def load_registry() -> dict:
    p = registry_path()
    if not p.exists():
        return {"version": 1, "fleets": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FleetError(f"cannot read fleet registry {p}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("fleets"), dict):
        raise FleetError(f"fleet registry {p} is malformed")
    return data


def save_registry(data: dict):
    p = registry_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    tmp.replace(p)


def fleet_key(directory: Path) -> str:
    return str(Path(directory).absolute().resolve())


def registry_conflicts(reg: dict, directory: Path, prefix: str, apps: list[dict]) -> list[str]:
    """Return human readable conflicts between a fleet and other registered fleets."""
    me = fleet_key(directory)
    problems = []
    projects = {a["project"] for a in apps}
    ports = {a["port"] for a in apps}
    for key, other in reg["fleets"].items():
        if key == me:
            continue
        if other.get("prefix") == prefix:
            problems.append(f"fleet prefix {prefix!r} is already used by {key}")
        for app in other.get("apps", []):
            if app.get("project") in projects:
                problems.append(f"compose project {app['project']!r} is already registered by {key}")
            if app.get("port") in ports:
                problems.append(f"port {app['port']} is already registered by {key} ({app.get('project')})")
    return problems


def register_fleet(directory: Path, prefix: str, apps: list[dict]):
    with registry_lock():
        reg = load_registry()
        problems = registry_conflicts(reg, directory, prefix, apps)
        if problems:
            raise FleetError("registry conflict: " + "; ".join(problems))
        reg["fleets"][fleet_key(directory)] = {
            "prefix": prefix,
            "apps": [{"name": a["name"], "project": a["project"], "port": a["port"]} for a in apps],
        }
        save_registry(reg)


def unregister_fleet(directory: Path):
    with registry_lock():
        reg = load_registry()
        if reg["fleets"].pop(fleet_key(directory), None) is not None:
            save_registry(reg)


# ---------------------------------------------------------------- ports and docker

def port_busy(port: int) -> bool:
    for host in ("127.0.0.1", "0.0.0.0"):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
            except OSError:
                return True
    return False


def docker_available() -> bool:
    return shutil.which("docker") is not None


def run_docker(args: list[str], *, env=None, input_bytes=None, stdout=None, timeout=None, check=True):
    """Run `docker ...`. stdout defaults to a pipe; pass a file object for streaming."""
    cmd = ["docker", *args]
    try:
        result = subprocess.run(
            cmd, env=env, input=input_bytes,
            stdout=subprocess.PIPE if stdout is None else stdout,
            stderr=subprocess.PIPE, timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise FleetError("docker is not installed or not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise FleetError(f"docker {' '.join(args[:2])} timed out") from exc
    if check and result.returncode != 0:
        err = (result.stderr or b"").decode("utf-8", "replace").strip()
        raise FleetError(f"docker {' '.join(args[:3])} failed (exit {result.returncode}): {err[-800:]}")
    return result


def docker_daemon_ok() -> bool:
    if not docker_available():
        return False
    try:
        return run_docker(["info", "--format", "{{.ServerVersion}}"], timeout=20, check=False).returncode == 0
    except FleetError:
        return False


def docker_names(kind: str) -> list[str]:
    """Names of existing containers, volumes or networks."""
    if kind == "container":
        args = ["ps", "-a", "--format", "{{.Names}}"]
    elif kind == "volume":
        args = ["volume", "ls", "--format", "{{.Name}}"]
    elif kind == "network":
        args = ["network", "ls", "--format", "{{.Name}}"]
    else:
        raise ValueError(kind)
    out = run_docker(args, timeout=30).stdout.decode("utf-8", "replace")
    return [line.strip() for line in out.splitlines() if line.strip()]


def belongs_to_project(resource: str, project: str) -> bool:
    return resource == project or resource.startswith(project + "-") or resource.startswith(project + "_")


def docker_resource_conflicts(projects: list[str]) -> list[str]:
    problems = []
    existing = {k: docker_names(k) for k in ("container", "volume", "network")}
    for project in projects:
        for kind, names in existing.items():
            hits = [n for n in names if belongs_to_project(n, project)]
            if hits:
                problems.append(f"{kind} names already used by compose project {project!r}: {', '.join(sorted(hits)[:5])}")
    return problems
