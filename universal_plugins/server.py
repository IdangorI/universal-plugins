from __future__ import annotations

import json
import re
import secrets
import shutil
import time
from pathlib import Path
from urllib.parse import quote

from universal_plugins import build as builder
from universal_plugins import logs, versions
from universal_plugins.project import Project
from universal_plugins.rcon import Rcon
from universal_plugins.scanner import SERVER_APIS, parse_build
from universal_plugins.util import (CliError, ago, download, free_port, http_get, http_json, java_major, kill_tree, mc_version_of,
                        pid_alive, read_json, read_text, spawn_detached, wait_until, which, write_json)

READY = re.compile(r"Done \([\d.,]+s\)!")
PLATFORMS = ("paper", "folia")
DEFAULT_PROPERTIES = {
    "server-ip": "127.0.0.1", "online-mode": "false", "enforce-secure-profile": "false", "enable-rcon": "true",
    "broadcast-rcon-to-ops": "false", "spawn-protection": "0", "view-distance": "6", "simulation-distance": "4",
    "level-type": "minecraft:flat", "generate-structures": "false", "max-players": "8", "motd": "universal-plugins test server",
    "sync-chunk-writes": "false",
    "generator-settings": '{"layers":[{"block":"minecraft:bedrock","height":1},{"block":"minecraft:dirt","height":2},'
                          '{"block":"minecraft:grass_block","height":1}],"biome":"minecraft:plains"}',
}
SKIPPED_FLAGS = {"-XX:+AlwaysPreTouch"}


def load(project: Project) -> dict:
    cfg = read_json(project.server_file)
    if not cfg:
        raise CliError("no test server configured; run `upl server setup`")
    return cfg


def save(project: Project, cfg: dict) -> None:
    write_json(project.server_file, cfg)


def directory(project: Project, cfg: dict) -> Path:
    return project.root / cfg["dir"]


def running(cfg: dict) -> bool:
    return pid_alive(cfg.get("pid"))


def rcon(cfg: dict, timeout: float = 10.0) -> Rcon:
    return Rcon("127.0.0.1", cfg["rcon_port"], cfg["rcon_password"], timeout)


def read_properties(path: Path) -> dict[str, str]:
    props = {}
    for line in read_text(path).splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            props[key.strip()] = value.strip().replace("\\:", ":").replace("\\=", "=")
    return props


def write_properties(path: Path, updates: dict[str, str]) -> None:
    props = read_properties(path) | updates
    body = "".join(f"{k}={v.replace(':', chr(92) + ':')}\n" for k, v in sorted(props.items()))
    path.write_text("#Minecraft server properties (managed by universal-plugins)\n" + body, encoding="utf-8")


def setup(project: Project, platform: str, version: str, channel: str, port: int | None, rcon_port: int | None,
          memory: str, java: str | None, accept_eula: bool, force: bool) -> list[str]:
    if platform not in PLATFORMS:
        raise CliError(f"platform must be one of {', '.join(PLATFORMS)}")
    previous = read_json(project.server_file) or {}
    if previous and running(previous):
        raise CliError("test server is running; stop it first (`upl server stop`)")
    all_versions = {v["id"]: v for v in versions.fill_versions(platform, ttl=600)}
    chosen = _choose_version(project, platform, version, all_versions)
    build = versions.pick_build(versions.fill_builds(platform, chosen["id"]), channel)
    if not build:
        raise CliError(f"no builds published for {platform} {chosen['id']}")
    artifact = build["downloads"]["server:default"]
    java = java or previous.get("java") or which("java")
    if not java:
        raise CliError("java not found; install a JDK or pass --java PATH")
    have = java_major(java)
    need = chosen.get("java", {}).get("version", {}).get("minimum")
    if need and (have or 0) < need:
        raise CliError(f"{platform} {chosen['id']} needs Java {need}+, but {java} is Java {have}; pass --java PATH")
    server_dir = project.ensure_dir() / "server"
    server_dir.mkdir(parents=True, exist_ok=True)
    jar = server_dir / artifact["name"]
    if force or not jar.exists():
        download(artifact["url"], jar, {"sha256": artifact["checksums"]["sha256"]})
    for old in server_dir.glob(f"{platform}-*.jar"):
        if old != jar:
            old.unlink()
    if accept_eula:
        (server_dir / "eula.txt").write_text("eula=true\n", encoding="utf-8")
    port = port or previous.get("port") or free_port(25565)
    rcon_port = rcon_port or previous.get("rcon_port") or free_port(25575)
    password = previous.get("rcon_password") or secrets.token_urlsafe(18)
    write_properties(server_dir / "server.properties", DEFAULT_PROPERTIES | {
        "server-port": str(port), "rcon.port": str(rcon_port), "rcon.password": password})
    flags = [f for f in chosen.get("java", {}).get("flags", {}).get("recommended", []) if f not in SKIPPED_FLAGS]
    cfg = {"platform": platform, "version": chosen["id"], "build": build["id"], "channel": build.get("channel"),
           "jar": jar.name, "dir": project.rel(server_dir), "port": port, "rcon_port": rcon_port, "rcon_password": password,
           "java": java, "memory": memory, "jvm_flags": flags, "pid": None, "started_at": None, "cursor": None}
    save(project, cfg)
    eula = read_properties(server_dir / "eula.txt").get("eula") == "true"
    out = [f"test server: {platform} {chosen['id']} build {build['id']} ({build.get('channel', '?')}) in {cfg['dir']}",
           f"address 127.0.0.1:{port} (offline mode) · rcon {rcon_port} · Java {have} · {memory} heap"]
    if build.get("channel") not in ("STABLE", "RECOMMENDED"):
        out.append(f"note: newest build is {build.get('channel')}; no stable build published for {chosen['id']} yet")
    if not eula:
        out.append("EULA not accepted: ask the user to agree to https://aka.ms/MinecraftEULA, then rerun with --accept-eula")
    return out


def _choose_version(project: Project, platform: str, requested: str, available: dict) -> dict:
    if requested not in ("auto", "latest"):
        if requested not in available:
            raise CliError(f"{platform} {requested} not found; known: {', '.join(list(available)[:12])} …")
        return available[requested]
    if requested == "auto":
        api = next((d for d in parse_build(project)["dependencies"] if d["artifact"] in SERVER_APIS | {"dev-bundle"}), None)
        mc = mc_version_of(api["version"]) if api and api["version"] else None
        if mc in available and available[mc].get("builds"):
            return available[mc]
    newest = versions.latest_supported(platform)
    if not newest:
        raise CliError(f"no {platform} versions available")
    return newest


def start(project: Project, wait: bool = True, timeout: int = 300) -> list[str]:
    cfg = load(project)
    if running(cfg):
        return [f"already running (pid {cfg['pid']}, started {ago(cfg['started_at'])})"]
    server_dir = directory(project, cfg)
    if read_properties(server_dir / "eula.txt").get("eula") != "true":
        raise CliError("EULA not accepted; ask the user, then run `upl server setup --accept-eula`")
    if not (server_dir / cfg["jar"]).exists():
        raise CliError("server jar missing; rerun `upl server setup`")
    (server_dir / "plugins").mkdir(exist_ok=True)
    cmd = [cfg["java"], f"-Xms{cfg['memory']}", f"-Xmx{cfg['memory']}", *cfg["jvm_flags"],
           "-Dterminal.jline=false", "-Dterminal.ansi=false", "-jar", cfg["jar"], "--nogui"]
    cfg["started_at"] = time.time()
    cfg["pid"] = spawn_detached(cmd, server_dir, server_dir / "console.log")
    cfg["cursor"] = {"file": "console.log", "offset": 0, "epoch": cfg["started_at"]}
    save(project, cfg)
    if not wait:
        return [f"starting (pid {cfg['pid']}); check with `upl server status` or `upl logs`"]
    return wait_ready(project, cfg, timeout)


def wait_ready(project: Project, cfg: dict, timeout: int) -> list[str]:
    console = directory(project, cfg) / "console.log"

    def state():
        if READY.search(read_text(console)):
            return "ready"
        if not running(cfg):
            return "dead"
        return None

    result = wait_until(state, timeout, 0.5)
    entries = logs.parse(read_text(console))
    problems = logs.summarize(entries, packages(project), "WARN", limit=60)
    hints = logs.diagnose(entries)
    if result == "ready":
        seconds = time.time() - cfg["started_at"]
        out = [f"server ready in {seconds:.0f}s · {cfg['platform']} {cfg['version']} · 127.0.0.1:{cfg['port']}"]
        plugins = logs.enabled_plugins(entries)
        out.append("enabled plugins: " + (", ".join(plugins) if plugins else "none"))
        set_cursor_to_end(project, cfg)
    elif result == "dead":
        out = ["server process exited during startup"]
        if not problems:
            problems = [l for l in read_text(console).strip().splitlines()[-25:]]
        cfg["pid"] = None
        save(project, cfg)
    else:
        out = [f"not ready after {timeout}s (still running, pid {cfg['pid']}); check `upl logs`"]
    if problems:
        out.append(f"startup warnings/errors ({len(problems)} lines):")
        out += problems
    out += [f"diagnosis: {h}" for h in hints]
    return out


def stop(project: Project, timeout: int = 60) -> list[str]:
    cfg = load(project)
    if not running(cfg):
        cfg["pid"] = None
        save(project, cfg)
        return ["not running"]
    try:
        with rcon(cfg, timeout=5) as r:
            r.command("stop")
    except CliError:
        pass
    graceful = wait_until(lambda: not running(cfg), timeout, 0.5)
    if not graceful:
        kill_tree(cfg["pid"])
        wait_until(lambda: not running(cfg), 10, 0.5)
    cfg["pid"] = None
    save(project, cfg)
    return ["stopped" if graceful else f"killed after {timeout}s without clean shutdown"]


def status(project: Project) -> list[str]:
    cfg = load(project)
    head = f"{cfg['platform']} {cfg['version']} build {cfg['build']} · {cfg['dir']} · 127.0.0.1:{cfg['port']}"
    if not running(cfg):
        return [head, "state: stopped"]
    out = [head, f"state: running (pid {cfg['pid']}, up since {ago(cfg['started_at'])})"]
    try:
        with rcon(cfg, timeout=5) as r:
            for command in ("list", "tps", "mspt", "plugins"):
                response = r.command(command)
                if response and "Unknown" not in response:
                    out.append(f"{command}: {' '.join(response.split())}")
    except CliError as e:
        out.append(f"rcon: {e}")
    return out


def deploy(project: Project, jar: str | None, do_build: bool, restart: bool) -> list[str]:
    cfg = load(project)
    out = []
    if do_build:
        from universal_plugins import scanner

        scan = read_json(project.scan_file) or scanner.scan(project)
        result = builder.run_build(project, builder.build_command(project, None, False, True, False, scan), 1800)
        parsed = builder.parse_output(project, result["output"])
        out.append(builder.render(project, result, parsed))
        if not result["ok"]:
            return out
    if jar:
        source = Path(jar).resolve()
        descriptor = builder.plugin_descriptor(source)
        if not descriptor:
            raise CliError(f"{jar} has no plugin descriptor")
        name = descriptor[1]
    else:
        artifact = builder.pick_artifact(builder.find_artifacts(project))
        if not artifact:
            raise CliError("no built plugin jar found; build first or pass the jar path")
        source, name = artifact["path"], artifact["name"]
    plugins_dir = directory(project, cfg) / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    for existing in plugins_dir.glob("*.jar"):
        found = builder.plugin_descriptor(existing)
        if found and found[1] == name and existing.name != source.name:
            existing.unlink()
    shutil.copy2(source, plugins_dir / source.name)
    out.append(f"deployed {project.rel(source)} as plugin {name}")
    if running(cfg) and restart:
        out += stop(project)
        out += start(project)
    elif not running(cfg):
        out.append("server is stopped; `upl server start` to load it")
    else:
        out.append("server still runs the old version; restart to load (avoid /reload)")
    return out


def add_plugin(project: Project, spec: str) -> list[str]:
    cfg = load(project)
    plugins_dir = directory(project, cfg) / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    if Path(spec).is_file():
        target = plugins_dir / Path(spec).name
        shutil.copy2(spec, target)
        return [f"copied {target.name}"]
    if spec.startswith(("http://", "https://")):
        name = spec.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
        name = name if name.endswith(".jar") else f"{name}.jar"
        download(spec, plugins_dir / name)
        return [f"downloaded {name}"]
    source, _, slug = spec.rpartition(":")
    errors = []
    if source in ("", "modrinth"):
        try:
            return _from_modrinth(slug, cfg, plugins_dir)
        except CliError as e:
            errors.append(f"modrinth: {e}")
    if source in ("", "hangar"):
        try:
            return _from_hangar(slug, cfg, plugins_dir)
        except CliError as e:
            errors.append(f"hangar: {e}")
    raise CliError(f"could not resolve {spec}: " + "; ".join(errors))


def _from_modrinth(slug: str, cfg: dict, plugins_dir: Path) -> list[str]:
    loaders = json.dumps(["folia"] if cfg["platform"] == "folia" else ["paper", "spigot", "bukkit"])
    base = f"https://api.modrinth.com/v2/project/{quote(slug)}/version?loaders={quote(loaders)}"
    entries = http_json(f"{base}&game_versions={quote(json.dumps([cfg['version']]))}") or http_json(base)
    if not entries:
        raise CliError("no compatible versions")
    release = next((e for e in entries if e.get("version_type") == "release"), entries[0])
    file = next((f for f in release["files"] if f.get("primary")), release["files"][0])
    download(file["url"], plugins_dir / file["filename"], {"sha512": file["hashes"]["sha512"]})
    exact = cfg["version"] in release.get("game_versions", [])
    note = "" if exact else f" (not tagged for {cfg['version']}; newest available)"
    return [f"installed {file['filename']} from Modrinth ({release['version_number']}, {release['version_type']}){note}"]


def _from_hangar(slug: str, cfg: dict, plugins_dir: Path) -> list[str]:
    api = "https://hangar.papermc.io/api/v1/projects"
    version = http_get(f"{api}/{slug}/latestrelease").decode().strip()
    name = f"{slug.rsplit('/', 1)[-1]}-{version}.jar"
    download(f"{api}/{slug}/versions/{version}/PAPER/download", plugins_dir / name)
    return [f"installed {name} from Hangar"]


def properties(project: Project, assignments: list[str]) -> list[str]:
    cfg = load(project)
    path = directory(project, cfg) / "server.properties"
    if not assignments:
        return [f"{k}={v}" for k, v in sorted(read_properties(path).items()) if k != "rcon.password"]
    updates = dict(a.split("=", 1) for a in assignments if "=" in a)
    if not updates:
        props = read_properties(path)
        return [f"{k}={props.get(k, '')}" for k in assignments]
    if "server-port" in updates:
        cfg["port"] = int(updates["server-port"])
    if "rcon.port" in updates:
        cfg["rcon_port"] = int(updates["rcon.port"])
    save(project, cfg)
    write_properties(path, updates)
    return [f"set {', '.join(updates)}" + ("; restart to apply" if running(cfg) else "")]


def reset_world(project: Project) -> list[str]:
    cfg = load(project)
    if running(cfg):
        raise CliError("stop the server first")
    server_dir = directory(project, cfg)
    level = read_properties(server_dir / "server.properties").get("level-name", "world")
    removed = []
    for path in server_dir.glob(f"{level}*"):
        if path.is_dir():
            shutil.rmtree(path)
            removed.append(path.name)
    return [f"removed {', '.join(removed)}" if removed else "no world folders found"]


def set_cursor_to_end(project: Project, cfg: dict) -> None:
    path, name = current_log(project, cfg)
    cfg["cursor"] = {"file": name, "offset": path.stat().st_size if path.exists() else 0, "epoch": cfg["started_at"]}
    save(project, cfg)


def current_log(project: Project, cfg: dict) -> tuple[Path, str]:
    server_dir = directory(project, cfg)
    latest = server_dir / "logs" / "latest.log"
    if latest.exists() and cfg.get("started_at") and latest.stat().st_mtime >= cfg["started_at"] - 1:
        return latest, "latest.log"
    return server_dir / "console.log", "console.log"


def new_log_text(project: Project, cfg: dict, advance: bool = True) -> str:
    path, name = current_log(project, cfg)
    cursor = cfg.get("cursor") or {}
    offset = cursor.get("offset", 0) if cursor.get("file") == name and cursor.get("epoch") == cfg.get("started_at") else 0
    text, offset = logs.read_from(path, offset)
    if advance:
        cfg["cursor"] = {"file": name, "offset": offset, "epoch": cfg.get("started_at")}
        save(project, cfg)
    return text


def packages(project: Project) -> list[str]:
    scan = read_json(project.scan_file) or {}
    return scan.get("index", {}).get("base_packages", [])


def log_tail(project: Project, limit: int = 40) -> list[str]:
    cfg = load(project)
    entries = logs.parse(new_log_text(project, cfg))
    lines = logs.summarize(entries, packages(project), "INFO", limit=limit)
    return (["server log:"] + lines + [f"diagnosis: {h}" for h in logs.diagnose(entries)]) if lines else []
