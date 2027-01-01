"""Lifecycle commands: up, down, status. Docker Compose is always called with an
explicit project name, project directory, compose file and env file, and with a
clean environment so shell variables cannot override the generated .env."""
from __future__ import annotations

import os
from pathlib import Path

from .cli import check_fleet, load_fleet, shell_overrides
from .common import (
    FleetError,
    belongs_to_project,
    docker_daemon_ok,
    load_registry,
    port_busy,
    read_env,
    registry_conflicts,
    unregister_fleet,
    warn,
)

PASSTHROUGH_ENV = (
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "TZ",
    "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY",
    "DOCKER_API_VERSION", "XDG_RUNTIME_DIR", "SSH_AUTH_SOCK",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SYSTEMROOT", "SystemRoot", "PROGRAMDATA", "USERPROFILE",
)


def clean_environment(base=None) -> dict:
    base = os.environ if base is None else base
    env = {k: base[k] for k in PASSTHROUGH_ENV if k in base}
    env.setdefault("PATH", os.defpath)
    return env


def project_dir(fleet: Path, app: str) -> Path:
    d = Path(fleet) / app
    if not (d / "docker-compose.yml").is_file() or not (d / ".env").is_file():
        raise FleetError(f"{app}: generated project files not found in {d}")
    return d


def compose_args(directory: Path, project: str, *args: str) -> list[str]:
    directory = Path(directory).absolute()
    return ["compose", "--project-name", project, "--project-directory", str(directory),
            "--env-file", str(directory / ".env"), "-f", str(directory / "docker-compose.yml"), *args]


def compose(directory: Path, project: str, *args: str, **kwargs):
    from . import common
    env = read_env(Path(directory) / ".env")
    shadow = shell_overrides(env)
    if shadow:
        warn(f"ignoring shell variables that would override .env: {', '.join(shadow)}")
    return common.run_docker(compose_args(directory, project, *args), env=clean_environment(), **kwargs)


def select_apps(fleet: Path, only: str | None):
    doc, apps = load_fleet(fleet)
    if only:
        apps = [a for a in apps if a["name"] == only]
        if not apps:
            raise FleetError(f"unknown app: {only}")
    return doc, apps


def require_docker():
    if not docker_daemon_ok():
        raise FleetError("Docker is not available or the Docker daemon is not running")


def _labelled(kind: str) -> list[tuple[str, str, str]]:
    """Return (name, compose project label, compose working_dir label) for containers, volumes or networks."""
    fmt = "{{.Names}}\t" if kind == "container" else "{{.Name}}\t"
    fmt += '{{.Label "com.docker.compose.project"}}\\t{{.Label "com.docker.compose.project.working_dir"}}'
    args = {"container": ["ps", "-a"], "volume": ["volume", "ls"], "network": ["network", "ls"]}[kind]
    from . import common
    out = common.run_docker([*args, "--format", fmt], timeout=30).stdout.decode("utf-8", "replace")
    rows = []
    for line in out.splitlines():
        parts = line.split("\t")
        if parts and parts[0].strip():
            parts += [""] * (3 - len(parts))
            rows.append((parts[0].strip(), parts[1].strip(), parts[2].strip()))
    return rows


def up_preflight(fleet: Path, apps: list[dict]):
    """Before starting: registry conflicts, foreign containers/volumes/networks, busy ports.

    Resources that carry this compose project label and were created from this app
    directory (for example volumes left after 'down') are ours and are allowed.
    """
    doc, _ = load_fleet(fleet)
    prefix = doc.get("prefix", "ts")
    problems = registry_conflicts(load_registry(), fleet, prefix, apps)
    resources = {k: _labelled(k) for k in ("container", "volume", "network")}
    for a in apps:
        project = a["project"]
        d = project_dir(fleet, a["name"]).absolute().resolve()
        mine = False
        for kind, rows in resources.items():
            for name, label, wd in rows:
                if label != project and not (not label and belongs_to_project(name, project)):
                    continue
                same_dir = bool(wd) and Path(wd).resolve() == d
                if label == project and same_dir:
                    mine = True
                    continue
                if label == project and not wd and kind != "container":
                    # Older Docker resources without a working_dir label: accept only if registered here.
                    mine = True
                    continue
                problems.append(f"existing {kind} {name!r} collides with compose project {project!r}")
        if port_busy(a["port"]) and not mine:
            problems.append(f"port {a['port']} for {a['name']} is already in use")
    if problems:
        raise FleetError("pre-flight check failed: " + "; ".join(dict.fromkeys(problems)))


def lifecycle(args) -> int:
    fleet = Path(args.directory)
    check_fleet(fleet)
    _, apps = select_apps(fleet, args.app)
    require_docker()
    if args.command == "up":
        up_preflight(fleet, apps)
        for a in apps:
            print(f"Starting {a['name']} ({a['project']}) on 127.0.0.1:{a['port']} ...")
            compose(project_dir(fleet, a["name"]), a["project"], "up", "-d", "--wait",
                    "--wait-timeout", str(args.wait_timeout), timeout=args.wait_timeout + 120)
        print(f"Started {len(apps)} project(s).")
        return 0
    if args.command == "down":
        for a in apps:
            extra = ["--volumes"] if args.volumes else []
            print(f"Stopping {a['name']} ({a['project']}){' and deleting its volumes' if args.volumes else ''} ...")
            compose(project_dir(fleet, a["name"]), a["project"], "down", "--remove-orphans", *extra, timeout=300)
        if args.forget:
            if args.app:
                raise FleetError("--forget works only for the whole fleet")
            unregister_fleet(fleet)
            print("Removed the fleet from the registry.")
        return 0
    # status
    failed = False
    for a in apps:
        res = compose(project_dir(fleet, a["name"]), a["project"], "ps", "-a", "--format",
                      "{{.Service}}\t{{.State}}\t{{.Health}}", timeout=60, check=False)
        print(f"== {a['name']} ({a['project']}) 127.0.0.1:{a['port']}")
        out = (res.stdout or b"").decode("utf-8", "replace").strip()
        if res.returncode != 0:
            failed = True
            print("  status unavailable")
        elif not out:
            print("  not created")
        else:
            for line in out.splitlines():
                print("  " + line.replace("\t", "  "))
    return 1 if failed else 0
