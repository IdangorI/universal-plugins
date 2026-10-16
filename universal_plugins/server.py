from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

from universal_plugins import build as builder
from universal_plugins import logs, versions
from universal_plugins.project import Project
from universal_plugins.rcon import Rcon
from universal_plugins.scanner import SERVER_APIS, parse_build
from universal_plugins.util import (CliError, ago, download, find_java, free_port, http_get, http_json, java_major, kill_tree,
                                    mc_version_of, pid_alive, read_json, read_text, spawn_detached, wait_until, which, write_json)

READY = re.compile(r"Done \([\d.,]+s\)!")
PLATFORMS = ("paper", "folia", "velocity")
BACKENDS = ("paper", "folia")
PROXY = "velocity"
MAIN = "main"
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
DEFAULT_PROPERTIES = {
    "server-ip": "127.0.0.1", "online-mode": "false", "enforce-secure-profile": "false", "enable-rcon": "true",
    "broadcast-rcon-to-ops": "false", "spawn-protection": "0", "view-distance": "6", "simulation-distance": "4",
    "level-type": "minecraft:flat", "generate-structures": "false", "max-players": "8", "motd": "universal-plugins test server",
    "sync-chunk-writes": "false",
    "generator-settings": '{"layers":[{"block":"minecraft:bedrock","height":1},{"block":"minecraft:dirt","height":2},'
                          '{"block":"minecraft:grass_block","height":1}],"biome":"minecraft:plains"}',
}
SKIPPED_FLAGS = {"-XX:+AlwaysPreTouch"}
DESCRIPTORS = {"paper": ("plugin.yml", "paper-plugin.yml"), "folia": ("plugin.yml", "paper-plugin.yml"), PROXY: ("velocity-plugin.json",)}

_selected: str | None = None
_in_network_setup = False


# ---------------------------------------------------------------- server registry
#
# The first server keeps its historical location (.universal-plugins/server.json + server/) and is called "main", so
# projects set up by older versions keep working. Further servers live in .universal-plugins/servers/<name>.json + <name>/.


def select(name: str | None) -> None:
    global _selected
    if name and name != "all" and not NAME.match(name):
        raise CliError(f"invalid server name {name!r}: use lowercase letters, digits, '-' and '_'")
    _selected = name


def selected() -> str:
    return _selected or os.environ.get("UPL_SERVER") or MAIN


@contextmanager
def using(name: str):
    previous = _selected
    select(name)
    try:
        yield
    finally:
        select(previous)


def config_path(project: Project, name: str) -> Path:
    return project.server_file if name == MAIN else project.dir / "servers" / f"{name}.json"


def names(project: Project) -> list[str]:
    found = [MAIN] if project.server_file.exists() else []
    return found + sorted(p.stem for p in (project.dir / "servers").glob("*.json"))


def configs(project: Project) -> list[dict]:
    out = []
    for name in names(project):
        cfg = read_json(config_path(project, name))
        if cfg:
            cfg["name"] = name
            out.append(cfg)
    return out


def load(project: Project, name: str | None = None) -> dict:
    name = name or selected()
    if name == "all":
        raise CliError("`-S all` is not supported by this command; pick one server with -S NAME (`upl server list`)")
    cfg = read_json(config_path(project, name))
    if not cfg:
        if name == MAIN and not names(project):
            raise CliError("no test server configured; run `upl server setup`")
        known = ", ".join(names(project)) or "none"
        raise CliError(f"no server named {name} (known: {known}); create it with `upl -S {name} server setup`")
    cfg["name"] = name
    return cfg


def save(project: Project, cfg: dict) -> None:
    write_json(config_path(project, cfg.get("name") or MAIN), cfg)


def directory(project: Project, cfg: dict) -> Path:
    return project.root / cfg["dir"]


def running(cfg: dict) -> bool:
    return pid_alive(cfg.get("pid"))


def is_proxy(cfg: dict) -> bool:
    return cfg.get("platform") == PROXY


def rcon(cfg: dict, timeout: float = 10.0) -> Rcon:
    if is_proxy(cfg):
        raise CliError(f"{cfg.get('name')} is a Velocity proxy, which has no console access; run proxy commands as a player "
                       f"(`upl client chat /server lobby`, `upl bot chat NAME /glist`) and read `upl -S {cfg.get('name')} logs`")
    return Rcon("127.0.0.1", cfg["rcon_port"], cfg["rcon_password"], timeout)


def used_ports(project: Project, exclude: str | None = None) -> set[int]:
    ports = set()
    for cfg in configs(project):
        if cfg["name"] != exclude:
            ports |= {p for p in (cfg.get("port"), cfg.get("rcon_port")) if p}
    return ports


def proxies_of(project: Project, name: str) -> list[dict]:
    return [c for c in configs(project) if is_proxy(c) and name in c.get("servers", [])]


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


# ---------------------------------------------------------------- setup


def setup(project: Project, platform: str, version: str, channel: str, port: int | None, rcon_port: int | None,
          memory: str, java: str | None, accept_eula: bool, force: bool) -> list[str]:
    if platform not in PLATFORMS:
        raise CliError(f"platform must be one of {', '.join(PLATFORMS)}")
    name = selected()
    previous = read_json(config_path(project, name)) or {}
    if previous and running(previous):
        raise CliError(f"server {name} is running; stop it first (`upl -S {name} server stop`)")
    all_versions = {v["id"]: v for v in versions.fill_versions(platform, ttl=600)}
    chosen = _choose_version(project, platform, version, all_versions)
    build = versions.pick_build(versions.fill_builds(platform, chosen["id"]), channel)
    if not build:
        raise CliError(f"no builds published for {platform} {chosen['id']}")
    artifact = build["downloads"]["server:default"]
    need = chosen.get("java", {}).get("version", {}).get("minimum")
    java, have, note = _pick_java(java or previous.get("java"), need, platform, chosen["id"])
    server_dir = project.ensure_dir() / ("server" if name == MAIN else f"servers/{name}")
    server_dir.mkdir(parents=True, exist_ok=True)
    jar = server_dir / artifact["name"]
    if force or not jar.exists():
        download(artifact["url"], jar, {"sha256": artifact["checksums"]["sha256"]})
    for old in server_dir.glob(f"{platform}-*.jar"):
        if old != jar:
            old.unlink()
    avoid = used_ports(project, exclude=name)
    port = port or previous.get("port") or free_port(25565, avoid)
    cfg = {"platform": platform, "version": chosen["id"], "build": build["id"], "channel": build.get("channel"),
           "jar": jar.name, "dir": project.rel(server_dir), "port": port, "java": java, "memory": memory,
           "jvm_flags": [f for f in chosen.get("java", {}).get("flags", {}).get("recommended", []) if f not in SKIPPED_FLAGS],
           "pid": None, "started_at": None, "cursor": None, "name": name}
    if platform == PROXY:
        cfg |= {"servers": previous.get("servers", []), "try": previous.get("try", []), "forwarding": previous.get("forwarding", "legacy")}
        save(project, cfg)
        out = [f"proxy {name}: velocity {chosen['id']} build {build['id']} in {cfg['dir']}",
               f"address 127.0.0.1:{port} (offline mode) · Java {have} · {memory} heap"]
        out += [note] if note else []
        if not cfg["servers"] and selected() == name and not _in_network_setup:
            out.append("no backend servers yet: `upl network setup --servers lobby,game` wires them up")
        return out
    if accept_eula:
        (server_dir / "eula.txt").write_text("eula=true\n", encoding="utf-8")
    rcon_port = rcon_port or previous.get("rcon_port") or free_port(25575, avoid | {port})
    password = previous.get("rcon_password") or secrets.token_urlsafe(18)
    write_properties(server_dir / "server.properties", DEFAULT_PROPERTIES | {
        "server-port": str(port), "rcon.port": str(rcon_port), "rcon.password": password})
    cfg |= {"rcon_port": rcon_port, "rcon_password": password}
    save(project, cfg)
    eula = read_properties(server_dir / "eula.txt").get("eula") == "true"
    label = "test server" if name == MAIN else f"server {name}"
    out = [f"{label}: {platform} {chosen['id']} build {build['id']} ({build.get('channel', '?')}) in {cfg['dir']}",
           f"address 127.0.0.1:{port} (offline mode) · rcon {rcon_port} · Java {have} · {memory} heap"]
    out += [note] if note else []
    if build.get("channel") not in ("STABLE", "RECOMMENDED"):
        out.append(f"note: newest build is {build.get('channel')}; no stable build published for {chosen['id']} yet")
    if not eula:
        out.append("EULA not accepted: ask the user to agree to https://aka.ms/MinecraftEULA, then rerun with --accept-eula")
    return out


def _pick_java(java: str | None, need: int | None, platform: str, version: str) -> tuple[str, int | None, str | None]:
    java = java or which("java")
    have = java_major(java) if java else None
    if need and (have or 0) < need:
        found, newest = find_java(need)
        if not found:
            hint = " (or `--version 3.4.0-SNAPSHOT`, which runs on Java 17+)" if platform == PROXY else ""
            raise CliError(f"{platform} {version} needs Java {need}+, but {java or 'java'} is Java {have} and no newer JDK was found "
                           f"(newest: {newest or 'none'}); install one or pass --java PATH{hint}")
        return found, java_major(found), f"using {found} (Java {need}+ required; {java} is Java {have})"
    if not java:
        raise CliError("java not found; install a JDK or pass --java PATH")
    return java, have, None


def _choose_version(project: Project, platform: str, requested: str, available: dict) -> dict:
    if requested not in ("auto", "latest"):
        if requested not in available:
            raise CliError(f"{platform} {requested} not found; known: {', '.join(list(available)[:12])} …")
        return available[requested]
    if requested == "auto" and platform != PROXY:
        api = next((d for d in parse_build(project)["dependencies"] if d["artifact"] in SERVER_APIS | {"dev-bundle"}), None)
        mc = mc_version_of(api["version"]) if api and api["version"] else None
        if mc in available and available[mc].get("builds"):
            return available[mc]
    newest = versions.latest_supported(platform)
    if not newest:
        raise CliError(f"no {platform} versions available")
    return newest


def remove(project: Project, name: str, files: bool) -> list[str]:
    if name == MAIN:
        raise CliError("the main server cannot be removed; `upl server setup` reconfigures it")
    cfg = load(project, name)
    out = []
    if running(cfg):
        with using(name):
            out += stop(project)
    config_path(project, name).unlink(missing_ok=True)
    for proxy in proxies_of(project, name):
        proxy["servers"] = [s for s in proxy["servers"] if s != name]
        proxy["try"] = [s for s in proxy.get("try", []) if s != name] or proxy["servers"][:1]
        save(project, proxy)
        out.append(f"removed {name} from proxy {proxy['name']}")
    if files:
        shutil.rmtree(directory(project, cfg), ignore_errors=True)
        out.append(f"deleted {cfg['dir']}")
    return out + [f"server {name} removed" + ("" if files else f" (files kept in {cfg['dir']}; --files deletes them)")]


def listing(project: Project) -> list[str]:
    out = []
    for cfg in configs(project):
        role = ""
        if is_proxy(cfg):
            role = f" · proxy for {', '.join(cfg.get('servers', [])) or 'nothing yet'}"
        elif proxies := proxies_of(project, cfg["name"]):
            role = f" · behind {', '.join(p['name'] for p in proxies)}"
        state = f"running (pid {cfg['pid']})" if running(cfg) else "stopped"
        out.append(f"{cfg['name']}: {cfg['platform']} {cfg['version']} · 127.0.0.1:{cfg['port']} · {state}{role}")
    return out or ["no servers (`upl server setup`)"]


# ---------------------------------------------------------------- network (Velocity proxy + backends)


def network_setup(project: Project, backends: list[str] | None, proxy: str, port: int | None, forwarding: str, version: str,
                  memory: str, backend_memory: str, java: str | None, accept_eula: bool) -> list[str]:
    existing = {c["name"]: c for c in configs(project)}
    if proxy in existing and not is_proxy(existing[proxy]):
        raise CliError(f"{proxy} is a {existing[proxy]['platform']} server, not a proxy; pick another name with --proxy")
    current = existing.get(proxy, {}).get("servers", [])
    backends = backends or current or [n for n, c in existing.items() if c["platform"] in BACKENDS]
    if not backends:
        raise CliError("no backend servers yet; pass --servers lobby,game (new ones copy the main server's platform, version and Java)")
    template = existing.get(MAIN) or next((c for c in existing.values() if c["platform"] in BACKENDS), None)
    out = []
    for name in backends:
        if name in existing:
            if existing[name]["platform"] not in BACKENDS:
                raise CliError(f"{name} is not a Paper/Folia server")
            continue
        if not template:
            raise CliError("set up one server first (`upl server setup`) so new backends can copy its platform, version and Java")
        eula = accept_eula or read_properties(directory(project, template) / "eula.txt").get("eula") == "true"
        with using(name):
            out += setup(project, template["platform"], template["version"], "stable", None, None, backend_memory,
                         template.get("java"), eula, False)
        if eula and not accept_eula:
            out.append(f"(EULA acceptance copied from {template['name']})")
    global _in_network_setup
    with using(proxy):
        if proxy not in existing:
            _in_network_setup = True
            try:
                out += setup(project, PROXY, version, "any", port, None, memory, java, False, False)
            finally:
                _in_network_setup = False
        cfg = load(project, proxy)
    cfg["servers"] = backends
    cfg["try"] = [s for s in cfg.get("try", []) if s in backends] or backends[:1]
    cfg["forwarding"] = forwarding
    save(project, cfg)
    out.append(f"network: players join the proxy at 127.0.0.1:{cfg['port']} and land on {cfg['try'][0]}; "
               f"backends {', '.join(backends)} ({forwarding} forwarding)")
    out.append("start everything with `upl network start`; switch servers in game with `/server <name>`")
    if forwarding == "legacy":
        out.append("backends accept players only through the proxy from now on (spigot.yml bungeecord: true is set on start)")
    return out


def network_status(project: Project) -> list[str]:
    proxies = [c for c in configs(project) if is_proxy(c)]
    if not proxies:
        return ["no proxy configured (`upl network setup --servers lobby,game`)"] + listing(project)
    out = []
    for proxy in proxies:
        out.append(f"proxy {proxy['name']}: 127.0.0.1:{proxy['port']} · {'running' if running(proxy) else 'stopped'} · "
                   f"{proxy.get('forwarding', 'legacy')} forwarding · try {', '.join(proxy.get('try', []))}")
        for name in proxy.get("servers", []):
            try:
                cfg = load(project, name)
            except CliError:
                out.append(f"  {name}: missing configuration")
                continue
            out.append(f"  {name}: {cfg['platform']} {cfg['version']} · 127.0.0.1:{cfg['port']} · {'running' if running(cfg) else 'stopped'}")
    return out


def network_members(project: Project) -> list[str]:
    members = []
    for proxy in (c for c in configs(project) if is_proxy(c)):
        members += [s for s in proxy.get("servers", []) if s not in members] + [proxy["name"]]
    if not members:
        raise CliError("no proxy configured (`upl network setup --servers lobby,game`)")
    return list(dict.fromkeys(members))


def _default_velocity_toml(jar: Path) -> str:
    try:
        with zipfile.ZipFile(jar) as z:
            return z.read("default-velocity.toml").decode("utf-8")
    except (KeyError, zipfile.BadZipFile, OSError):
        return ('config-version = "2.7"\nbind = "0.0.0.0:25565"\nmotd = "A Velocity Server"\nshow-max-players = 500\n'
                'online-mode = true\nforce-key-authentication = true\nplayer-info-forwarding-mode = "NONE"\n'
                'forwarding-secret-file = "forwarding.secret"\n\n[servers]\ntry = []\n\n[forced-hosts]\n\n[advanced]\n'
                'login-ratelimit = 3000\n\n[query]\nenabled = false\n')


def _toml_rewrite(text: str, top: dict[str, str], tables: dict[str, list[str]], keys: dict[str, dict[str, str]]) -> str:
    """Set top-level keys, replace whole table bodies, and set keys inside tables, keeping everything else as written."""
    out, table, skipping = [], None, False
    seen_top: set[str] = set()

    def flush_top():
        out.extend(f"{k} = {v}" for k, v in top.items() if k not in seen_top)
        seen_top.update(top)

    for line in text.splitlines():
        header = re.match(r"^\s*\[([^\[\]]+)\]\s*$", line)
        if header:
            if table is None:
                flush_top()
            table = header.group(1).strip()
            skipping = table in tables
            out.append(line)
            if skipping:
                out.extend(tables[table])
                out.append("")
            continue
        if skipping:
            continue
        key = re.match(r"^\s*([\w.-]+|\"[^\"]+\")\s*=", line)
        if key:
            name = key.group(1).strip('"')
            wanted = top if table is None else keys.get(table, {})
            if name in wanted:
                out.append(f"{name} = {wanted[name]}")
                if table is None:
                    seen_top.add(name)
                continue
        out.append(line)
    if table is None:
        flush_top()
    for name, body in tables.items():
        if not re.search(rf"^\s*\[{re.escape(name)}\]\s*$", text, re.M):
            out += ["", f"[{name}]", *body]
    return "\n".join(out) + "\n"


def write_velocity_config(project: Project, cfg: dict) -> list[str]:
    server_dir = directory(project, cfg)
    path = server_dir / "velocity.toml"
    base = read_text(path) or _default_velocity_toml(server_dir / cfg["jar"])
    lines, missing = [], []
    for name in cfg.get("servers", []):
        try:
            lines.append(f'{name} = "127.0.0.1:{load(project, name)["port"]}"')
        except CliError:
            missing.append(name)
    order = [s for s in cfg.get("try", []) if s not in missing] or [s for s in cfg.get("servers", []) if s not in missing][:1]
    lines.append("try = [" + ", ".join(json.dumps(s) for s in order) + "]")
    mode = {"legacy": '"LEGACY"', "none": '"NONE"'}.get(cfg.get("forwarding", "legacy"), '"LEGACY"')
    top = {"bind": json.dumps(f"127.0.0.1:{cfg['port']}"), "online-mode": "false", "force-key-authentication": "false",
           "player-info-forwarding-mode": mode, "motd": json.dumps("universal-plugins test network")}
    path.write_text(_toml_rewrite(base, top, {"servers": lines, "forced-hosts": []}, {"advanced": {"login-ratelimit": "0"}}),
                    encoding="utf-8")
    return [f"proxy config: missing backends {', '.join(missing)} skipped"] if missing else []


def _apply_forwarding(project: Project, cfg: dict) -> None:
    """Backends behind a proxy with legacy forwarding need spigot.yml bungeecord: true; undo it when they leave."""
    want = any(p.get("forwarding", "legacy") == "legacy" for p in proxies_of(project, cfg["name"]))
    if not want and not cfg.get("bungeecord"):
        return
    server_dir = directory(project, cfg)
    spigot = server_dir / "spigot.yml"
    text = read_text(spigot)
    if text:
        if re.search(r"^\s+bungeecord:\s*(true|false)\s*$", text, re.M):
            text = re.sub(r"^(\s+bungeecord:\s*)(true|false)\s*$", rf"\g<1>{str(want).lower()}", text, count=1, flags=re.M)
        elif want:
            text = re.sub(r"^settings:\s*$", "settings:\n  bungeecord: true", text, count=1, flags=re.M)
        spigot.write_text(text, encoding="utf-8")
    elif want:
        spigot.write_text("settings:\n  bungeecord: true\n", encoding="utf-8")
    paper = server_dir / "config" / "paper-global.yml"
    paper_text = read_text(paper)
    if paper_text:
        updated = re.sub(r"(bungee-cord:\s*\n\s+online-mode:\s*)(true|false)", rf"\g<1>{str(not want).lower()}", paper_text, count=1)
        if updated != paper_text:
            paper.write_text(updated, encoding="utf-8")
    cfg["bungeecord"] = want
    save(project, cfg)


def route(project: Project, name: str | None = None) -> dict:
    """How a player reaches server `name`: directly, or through a running proxy and then `/server name`."""
    if name is None and _selected is None and not os.environ.get("UPL_SERVER"):
        main = read_json(config_path(project, MAIN))
        proxy = next((c for c in configs(project) if is_proxy(c) and running(c)), None)
        if proxy and not (main and running(main)):
            name = proxy["name"]
    cfg = load(project, name)
    if is_proxy(cfg):
        if not running(cfg):
            raise CliError(f"proxy {cfg['name']} is not running (`upl network start`)")
        first = (cfg.get("try") or cfg.get("servers") or [None])[0]
        return {"port": cfg["port"], "proxy": cfg["name"], "land": first, "target": first, "watch": [cfg["name"], *cfg.get("servers", [])],
                "version": _version_of(project, first)}
    for proxy in proxies_of(project, cfg["name"]):
        if running(proxy):
            first = (proxy.get("try") or proxy["servers"])[0]
            return {"port": proxy["port"], "proxy": proxy["name"], "land": first, "target": cfg["name"],
                    "watch": [proxy["name"], *proxy["servers"]], "version": _version_of(project, first)}
        if cfg.get("bungeecord"):
            raise CliError(f"{cfg['name']} only accepts players through proxy {proxy['name']}, which is not running "
                           f"(`upl network start` or `upl -S {proxy['name']} server start`)")
    if not running(cfg):
        raise CliError(f"server {cfg['name']} is not running (`upl{'' if cfg['name'] == MAIN else ' -S ' + cfg['name']} server start`)")
    return {"port": cfg["port"], "proxy": None, "land": cfg["name"], "target": cfg["name"], "watch": [cfg["name"]], "version": None}


def _version_of(project: Project, name: str | None) -> str | None:
    try:
        return load(project, name)["version"] if name else None
    except CliError:
        return None


def op_everywhere(project: Project, player: str, watch: list[str]) -> None:
    for name in watch:
        try:
            cfg = load(project, name)
        except CliError:
            continue
        if not is_proxy(cfg) and running(cfg):
            try:
                with rcon(cfg) as r:
                    r.command(f"op {player}")
            except CliError:
                pass


# ---------------------------------------------------------------- lifecycle


def start(project: Project, wait: bool = True, timeout: int = 300) -> list[str]:
    cfg = load(project)
    if running(cfg):
        return [f"already running (pid {cfg['pid']}, started {ago(cfg['started_at'])})"]
    server_dir = directory(project, cfg)
    if not (server_dir / cfg["jar"]).exists():
        raise CliError("server jar missing; rerun `upl server setup`")
    notes, extra = [], []
    if is_proxy(cfg):
        notes += write_velocity_config(project, cfg)
    else:
        if read_properties(server_dir / "eula.txt").get("eula") != "true":
            raise CliError("EULA not accepted; ask the user, then run `upl server setup --accept-eula`")
        (server_dir / "plugins").mkdir(exist_ok=True)
        _apply_forwarding(project, cfg)
        from universal_plugins import agent
        notes += agent.install(project, cfg)
        extra = agent.jvm_flags(project)
    cmd = [cfg["java"], f"-Xms{cfg['memory']}", f"-Xmx{cfg['memory']}", *cfg["jvm_flags"], *extra,
           "-Dterminal.jline=false", "-Dterminal.ansi=false", "-jar", cfg["jar"]] + ([] if is_proxy(cfg) else ["--nogui"])
    cfg["started_at"] = time.time()
    cfg["pid"] = spawn_detached(cmd, server_dir, server_dir / "console.log")
    cfg["cursor"] = {"file": "console.log", "offset": 0, "epoch": cfg["started_at"]}
    cfg.pop("agent_cursor", None)
    save(project, cfg)
    if not wait:
        return notes + [f"starting (pid {cfg['pid']}); check with `upl server status` or `upl logs`"]
    return notes + wait_ready(project, cfg, timeout)


def start_many(project: Project, targets: list[str], timeout: int = 300) -> list[str]:
    """Start several servers in parallel and wait for all of them."""
    out, waiting = [], []
    for name in targets:
        with using(name):
            try:
                lines = start(project, wait=False)
            except CliError as e:
                out.append(f"[{name}] error: {e}")
                continue
            if lines and lines[-1].startswith("already running"):
                out.append(f"[{name}] {lines[-1]}")
            else:
                out += [f"[{name}] {l}" for l in lines[:-1]]
                waiting.append(name)
    for name in waiting:
        cfg = load(project, name)
        remaining = max(30, int(timeout - (time.time() - (cfg.get("started_at") or time.time()))))
        out += [f"[{name}] {l}" for l in wait_ready(project, cfg, remaining)]
    return out


def stop_many(project: Project, targets: list[str]) -> list[str]:
    out = []
    for name in sorted(targets, key=lambda n: not is_proxy(load(project, n))):
        with using(name):
            out += [f"[{name}] {l}" for l in stop(project)]
    return out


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
        out = [f"{'proxy' if is_proxy(cfg) else 'server'} ready in {seconds:.0f}s · {cfg['platform']} {cfg['version']} · 127.0.0.1:{cfg['port']}"]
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
    graceful = False
    if is_proxy(cfg):
        if os.name != "nt":
            import signal
            try:
                os.kill(cfg["pid"], signal.SIGTERM)
            except OSError:
                pass
            graceful = wait_until(lambda: not running(cfg), 15, 0.5)
    else:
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
    if is_proxy(cfg) and not graceful:
        return ["stopped"]
    return ["stopped" if graceful else f"killed after {timeout}s without clean shutdown"]


def status(project: Project) -> list[str]:
    cfg = load(project)
    head = f"{cfg['platform']} {cfg['version']} build {cfg['build']} · {cfg['dir']} · 127.0.0.1:{cfg['port']}"
    if not running(cfg):
        return [head, "state: stopped"]
    out = [head, f"state: running (pid {cfg['pid']}, up since {ago(cfg['started_at'])})"]
    if is_proxy(cfg):
        return out + network_status(project)[1:]
    try:
        with rcon(cfg, timeout=5) as r:
            for command in ("list", "tps", "mspt", "plugins"):
                response = r.command(command)
                if response and "Unknown" not in response:
                    out.append(f"{command}: {' '.join(response.split())}")
    except CliError as e:
        out.append(f"rcon: {e}")
    return out


def build_plugin(project: Project) -> tuple[bool, str]:
    from universal_plugins import scanner

    scan = read_json(project.scan_file) or scanner.scan(project)
    result = builder.run_build(project, builder.build_command(project, None, False, True, False, scan), 1800)
    parsed = builder.parse_output(project, result["output"])
    return result["ok"], builder.render(project, result, parsed)


def deploy(project: Project, jar: str | None, do_build: bool, restart: bool) -> list[str]:
    cfg = load(project)
    out = []
    if do_build:
        ok, report = build_plugin(project)
        out.append(report)
        if not ok:
            return out
    out += copy_plugin(project, cfg, jar)
    if running(cfg) and restart:
        out += stop(project)
        out += start(project)
    elif not running(cfg):
        out.append("server is stopped; `upl server start` to load it")
    else:
        out.append("server still runs the old version; restart to load (avoid /reload)")
    return out


def copy_plugin(project: Project, cfg: dict, jar: str | None) -> list[str]:
    kinds = DESCRIPTORS.get(cfg["platform"], DESCRIPTORS["paper"])
    if jar:
        source = Path(jar).resolve()
        descriptor = builder.plugin_descriptor(source)
        if not descriptor:
            raise CliError(f"{jar} has no plugin descriptor")
        if descriptor[0] not in kinds:
            raise CliError(f"{source.name} is a {descriptor[0]} plugin; {cfg['name']} ({cfg['platform']}) needs {' or '.join(kinds)}")
        name = descriptor[1]
    else:
        artifacts = [a for a in builder.find_artifacts(project) if a["kind"] in kinds]
        artifact = builder.pick_artifact(artifacts)
        if not artifact:
            what = "Velocity plugin (velocity-plugin.json)" if is_proxy(cfg) else "plugin jar"
            raise CliError(f"no built {what} found; build first or pass the jar path")
        source, name = artifact["path"], artifact["name"]
    plugins_dir = directory(project, cfg) / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    for existing in plugins_dir.glob("*.jar"):
        found = builder.plugin_descriptor(existing)
        if found and found[1] == name and existing.name != source.name:
            existing.unlink()
    shutil.copy2(source, plugins_dir / source.name)
    return [f"deployed {project.rel(source)} as plugin {name}"]


def deploy_many(project: Project, targets: list[str], jar: str | None, do_build: bool, restart: bool, timeout: int = 300) -> list[str]:
    """Build once, copy the matching jar to every target (Paper jars to backends, Velocity jars to proxies), restart in parallel."""
    out = []
    if do_build:
        ok, report = build_plugin(project)
        out.append(report)
        if not ok:
            return out
    restarted = []
    for name in targets:
        cfg = load(project, name)
        try:
            out += [f"[{name}] {l}" for l in copy_plugin(project, cfg, jar)]
        except CliError as e:
            out.append(f"[{name}] skipped: {e}")
            continue
        if running(cfg) and restart:
            restarted.append(name)
    if restarted:
        out += stop_many(project, restarted)
        out += start_many(project, restarted, timeout)
    stopped = [n for n in targets if not running(load(project, n))]
    if stopped and not restart:
        out.append(f"stopped: {', '.join(stopped)} (`upl -S all server start` loads the new jars)")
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
    loaders = json.dumps({"folia": ["folia"], PROXY: ["velocity"]}.get(cfg["platform"], ["paper", "spigot", "bukkit"]))
    base = f"https://api.modrinth.com/v2/project/{quote(slug)}/version?loaders={quote(loaders)}"
    entries = (http_json(base) if is_proxy(cfg) else None) or \
        http_json(f"{base}&game_versions={quote(json.dumps([cfg['version']]))}") or http_json(base)
    if not entries:
        raise CliError("no compatible versions")
    release = next((e for e in entries if e.get("version_type") == "release"), entries[0])
    file = next((f for f in release["files"] if f.get("primary")), release["files"][0])
    download(file["url"], plugins_dir / file["filename"], {"sha512": file["hashes"]["sha512"]})
    exact = is_proxy(cfg) or cfg["version"] in release.get("game_versions", [])
    note = "" if exact else f" (not tagged for {cfg['version']}; newest available)"
    return [f"installed {file['filename']} from Modrinth ({release['version_number']}, {release['version_type']}){note}"]


def _from_hangar(slug: str, cfg: dict, plugins_dir: Path) -> list[str]:
    api = "https://hangar.papermc.io/api/v1/projects"
    version = http_get(f"{api}/{slug}/latestrelease").decode().strip()
    name = f"{slug.rsplit('/', 1)[-1]}-{version}.jar"
    platform = "VELOCITY" if is_proxy(cfg) else "PAPER"
    download(f"{api}/{slug}/versions/{version}/{platform}/download", plugins_dir / name)
    return [f"installed {name} from Hangar"]


def properties(project: Project, assignments: list[str]) -> list[str]:
    cfg = load(project)
    if is_proxy(cfg):
        raise CliError(f"{cfg['name']} is a Velocity proxy: its settings live in {cfg['dir']}/velocity.toml "
                       "(bind, online-mode, forwarding, servers and try are rewritten on every start)")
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
    if is_proxy(cfg):
        raise CliError("a proxy has no world")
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


# ---------------------------------------------------------------- logs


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


def activity(project: Project, watch: list[str] | None = None, limit: int = 40) -> list[str]:
    """New log lines and agent events from the servers an action may have touched (all running ones in a network)."""
    from universal_plugins import agent

    if watch is None:
        running_names = [c["name"] for c in configs(project) if running(c)]
        watch = running_names if len(running_names) > 1 else [selected()]
    out = []
    for name in watch:
        try:
            cfg = load(project, name)
        except CliError:
            continue
        if not running(cfg) and len(watch) > 1:
            continue
        entries = logs.parse(new_log_text(project, cfg))
        label = "server log:" if len(watch) == 1 else f"server log [{name}]:"
        lines = logs.summarize(entries, packages(project), "INFO", limit=limit)
        if lines:
            out += [label] + lines + [f"diagnosis: {h}" for h in logs.diagnose(entries)]
        events = agent.recent(project, cfg)
        if events:
            out += ["agent:" if len(watch) == 1 else f"agent [{name}]:"] + events
    return out
