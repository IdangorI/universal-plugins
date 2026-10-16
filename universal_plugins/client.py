from __future__ import annotations

import hashlib
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from universal_plugins import __version__, logs, server
from universal_plugins.desktop import Window, desktop
from universal_plugins.project import Project
from universal_plugins.util import (CACHE_DIR, CliError, java_major, kill_tree, pid_alive, read_json, read_text, spawn_detached,
                                    truncate, version_key, wait_until, which, write_json)

GAME_HOME = CACHE_DIR / "client"
OS_NAME = "windows" if os.name == "nt" else "osx" if sys.platform == "darwin" else "linux"
JOINED = re.compile(r"\b(\w{1,16}) joined the game")
LOST = re.compile(r"\b(\w{1,16}) lost connection: (.+)")
CLIENT_PROBLEM = re.compile(r"Disconnected|Connection lost|Couldn't connect|Failed to connect|Incompatible|Outdated|kicked", re.I)
CHAT = re.compile(r"\[CHAT\] (.*)")
CONNECTING = re.compile(r"Connecting to [\w.:\[\]-]+(?:, |:)\d+")
STALL_SECONDS = 45
REFUSED = (
    re.compile(r"^(?P<who>.+?) lost connection: (?P<why>.+)$"),
    re.compile(r"^Disconnecting (?P<who>.+?): (?P<why>.+)$"),
    re.compile(r"^\[connected player\] (?P<who>\w{1,16}) \([^)]*\)(?::| has)? ?(?P<why>(?:kicked from server|unable to connect|disconnected while).*)$"),
    re.compile(r"^\[initial connection\] (?P<who>\S+?)(?: \([^)]*\))?:? (?P<why>.*(?:disconnect|refused|outdated|incompatible).*)$", re.I),
)
GAME_OPTIONS = {
    "pauseOnLostFocus": "false", "onboardAccessibility": "false", "skipMultiplayerWarning": "true",
    "joinedFirstServer": "true", "tutorialStep": "none", "narrator": "0", "realmsNotifications": "false",
    "guiScale": "2", "renderDistance": "8", "simulationDistance": "6", "soundCategory_master": "0.0",
    "lang": "en_us", "fullscreen": "false",
}
STORE_LAUNCHER = "shell:AppsFolder\\Microsoft.4297127D64EC6_8wekyb3d8bbwe!Minecraft"
LOADERS = ("neoforge", "forge", "fabric", "quilt", "optifine")
OFFICIAL = "Minecraft Launcher"
LAUNCHER_RANK = {OFFICIAL: 0, "MultiMC": 1, "Prism Launcher": 2, "CurseForge": 3, "Modrinth App": 4, "TLauncher": 5}
VIA_KEYS = {OFFICIAL: "launcher", "MultiMC": "multimc", "Prism Launcher": "prism"}
INSTALL_ID = "universal-plugins-{version}"
INSTALL_NAME = "Universal Plugins {version}"


@dataclass
class Install:
    launcher: str
    root: Path
    versions: list[dict] = field(default_factory=list)


@dataclass
class InstanceLauncher:
    name: str
    command: list[str]
    instances_dir: Path


@dataclass
class Instance:
    launcher: InstanceLauncher
    id: str
    name: str
    version: str
    loader: str | None
    game_dir: Path


@dataclass
class Option:
    via: str
    source: str
    version: str
    label: str
    install: Install | None = None
    version_id: str | None = None
    instance: Instance | None = None
    game_dir: Path | None = None


def _home(*parts: str) -> Path:
    return Path.home().joinpath(*parts)


def _appdata() -> Path:
    return Path(os.environ.get("APPDATA") or _home("AppData", "Roaming"))


def _local_appdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or _home("AppData", "Local"))


def _data_dirs(name: str) -> list[Path]:
    if os.name == "nt":
        return [_appdata() / name]
    if sys.platform == "darwin":
        return [_home("Library", "Application Support", name)]
    return [_home(".local", "share", name)]


def official_root() -> Path:
    if os.name == "nt":
        return _appdata() / ".minecraft"
    if sys.platform == "darwin":
        return _home("Library", "Application Support", "minecraft")
    return _home(".minecraft")


def _game_roots() -> list[tuple[str, Path]]:
    roots = [(OFFICIAL, official_root()), ("CurseForge", _home("curseforge", "minecraft", "Install"))]
    roots += [("Modrinth App", d / "meta") for n in ("ModrinthApp", "com.modrinth.theseus") for d in _data_dirs(n)]
    roots += [("TLauncher", _appdata() / ".tlauncher" / "legacy" / "Minecraft" / "game")] if os.name == "nt" else []
    return roots


def _profile_info(path: Path) -> dict | None:
    data = read_json(path)
    if not isinstance(data, dict) or "id" not in data:
        return None
    parent = data.get("inheritsFrom")
    lowered = data["id"].lower()
    loader = next((l for l in LOADERS if l in lowered), "modded" if parent else None)
    return {"id": data["id"], "mc": parent or data["id"], "loader": loader, "type": data.get("type", "release")}


def _versions(root: Path) -> list[dict]:
    found = []
    for directory in sorted((root / "versions").glob("*/")):
        info = _profile_info(directory / f"{directory.name}.json")
        if not info:
            continue
        jar_owner = root / "versions" / info["mc"] / f"{info['mc']}.jar"
        info["launchable"] = jar_owner.exists() and info["loader"] in (None, "fabric", "quilt")
        found.append(info)
    return found


def _first_existing(candidates: list) -> list[str] | None:
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return [str(candidate)]
    return None


def _multimc_command(configured: str | None) -> list[str] | None:
    candidates = [configured, which("MultiMC", "multimc")]
    if os.name == "nt":
        program_files = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        candidates += [_local_appdata() / "Programs" / "MultiMC" / "MultiMC.exe", _home("MultiMC", "MultiMC.exe"),
                       _home("Desktop", "MultiMC", "MultiMC.exe"), _home("Downloads", "MultiMC", "MultiMC.exe"),
                       _home("Documents", "MultiMC", "MultiMC.exe"), _appdata() / "MultiMC" / "MultiMC.exe",
                       program_files / "MultiMC" / "MultiMC.exe", Path("C:/MultiMC/MultiMC.exe"), Path("C:/Games/MultiMC/MultiMC.exe")]
    elif sys.platform == "darwin":
        candidates += [Path("/Applications/MultiMC.app/Contents/MacOS/MultiMC")]
    else:
        candidates += [Path("/opt/multimc/run.sh"), _home(".local", "share", "multimc", "MultiMC"), _home("MultiMC", "MultiMC")]
    return _first_existing(candidates)


def _prism_command(configured: str | None) -> list[str] | None:
    candidates = [configured, which("prismlauncher", "PrismLauncher")]
    if os.name == "nt":
        candidates += [_local_appdata() / "Programs" / "PrismLauncher" / "prismlauncher.exe",
                       _appdata() / "PrismLauncher" / "prismlauncher.exe"]
    elif sys.platform == "darwin":
        candidates += [Path("/Applications/Prism Launcher.app/Contents/MacOS/prismlauncher")]
    found = _first_existing(candidates)
    if not found and sys.platform.startswith("linux") and which("flatpak"):
        proc = subprocess.run(["flatpak", "info", "org.prismlauncher.PrismLauncher"], capture_output=True)
        if proc.returncode == 0:
            return ["flatpak", "run", "org.prismlauncher.PrismLauncher"]
    return found


def _instance_launcher(name: str, command: list[str], data_dirs: list[Path], cfg_name: str) -> InstanceLauncher:
    exe_dir = Path(command[0]).parent if Path(command[0]).is_file() else None
    dirs = ([exe_dir] if exe_dir else []) + data_dirs
    data = next((d for d in dirs if (d / cfg_name).is_file()), None) or next((d for d in dirs if (d / "instances").is_dir()), dirs[0])
    match = re.search(r"^InstanceDir=(.+)$", read_text(data / cfg_name), re.M)
    base = Path(match.group(1).strip()) if match else Path("instances")
    return InstanceLauncher(name, command, base if base.is_absolute() else data / base)


def instance_launchers(prefs: dict) -> list[InstanceLauncher]:
    found = []
    multimc = _multimc_command(prefs.get("client.multimc"))
    if multimc:
        packaged = [_home("Library", "Application Support", "MultiMC")] if sys.platform == "darwin" else \
            [_home(".local", "share", "multimc")] if os.name != "nt" else []
        found.append(_instance_launcher("MultiMC", multimc, packaged, "multimc.cfg"))
    prism = _prism_command(prefs.get("client.prism"))
    if prism:
        data = _data_dirs("PrismLauncher") + [_home(".var", "app", "org.prismlauncher.PrismLauncher", "data", "PrismLauncher")]
        found.append(_instance_launcher("Prism Launcher", prism, data, "prismlauncher.cfg"))
    return found


def _game_dir(instance_dir: Path) -> Path:
    return next((instance_dir / d for d in (".minecraft", "minecraft") if (instance_dir / d).is_dir()), instance_dir / ".minecraft")


def _instances(launcher: InstanceLauncher) -> list[Instance]:
    instances = []
    for pack in sorted(launcher.instances_dir.glob("*/mmc-pack.json")):
        components = (read_json(pack) or {}).get("components", [])
        mc = next((c.get("version") or c.get("cachedVersion") for c in components if c.get("uid") == "net.minecraft"), None)
        if not mc:
            continue
        uids = " ".join(c.get("uid", "") for c in components).lower()
        loader = next((l for l in LOADERS if l in uids), None)
        title = re.search(r"^name=(.+)$", read_text(pack.parent / "instance.cfg"), re.M)
        instances.append(Instance(launcher, pack.parent.name, title.group(1).strip() if title else pack.parent.name, mc, loader,
                                  _game_dir(pack.parent)))
    return instances


def _official_launcher() -> list[str] | None:
    if os.name == "nt":
        for path in (Path("C:/XboxGames/Minecraft Launcher/Content/Minecraft.exe"),
                     Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Minecraft Launcher" / "MinecraftLauncher.exe"):
            if path.exists():
                return [str(path)]
        if any((_local_appdata() / "Packages").glob("Microsoft.4297127D64EC6_*")):
            return ["explorer.exe", STORE_LAUNCHER]
        return None
    if sys.platform == "darwin":
        return ["open", "-a", "Minecraft"] if Path("/Applications/Minecraft.app").exists() else None
    found = which("minecraft-launcher")
    return [found] if found else None


def detect(prefs: dict | None = None) -> dict:
    prefs = prefs or {}
    installs = [Install(name, root, _versions(root)) for name, root in _game_roots() if (root / "versions").is_dir()]
    launchers = instance_launchers(prefs)
    return {
        "installs": [i for i in installs if i.versions],
        "launchers": launchers,
        "instances": [inst for launcher in launchers for inst in _instances(launcher)],
        "official": _official_launcher(),
    }


def bot_availability() -> str:
    node = which("node", "node.exe")
    if not node:
        return "not available (Node.js 22+ not found)"
    version = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip()
    installed = (CACHE_DIR / "bot" / "node_modules" / "mineflayer").exists()
    return f"available (node {version}, mineflayer {'installed' if installed else 'not installed: `upl bot install`'})"


def options(found: dict) -> list[Option]:
    result = []
    for install in found["installs"]:
        for v in install.versions:
            if v["launchable"]:
                label = f"{install.launcher} files, {v['id']}{' (' + v['loader'] + ')' if v['loader'] else ''}, offline profile"
                result.append(Option("direct", install.launcher, v["mc"], label, install=install, version_id=v["id"]))
    for inst in found["instances"]:
        label = f"{inst.launcher.name} instance \"{inst.name}\" ({inst.version}{', ' + inst.loader if inst.loader else ''}), your account"
        result.append(Option(VIA_KEYS[inst.launcher.name], inst.launcher.name, inst.version, label, instance=inst))
    if found["official"]:
        result.append(Option("launcher", OFFICIAL, "", "official Minecraft Launcher (you press Play and join manually)",
                             game_dir=official_root()))
    return result


def _filter(choices: list[Option], via: str | None, version: str | None, instance: str | None) -> list[Option]:
    pool = [o for o in choices if not via or o.via == via]
    if instance:
        pool = [o for o in pool if o.instance and instance.lower() in (o.instance.id.lower(), o.instance.name.lower())]
    if version:
        pool = [o for o in pool if o.version == version or o.version_id == version or o.via == "launcher"]
    return pool


def choose(pool: list[Option], target: str) -> Option:
    if not pool:
        raise CliError("no matching Minecraft client found; run `upl client detect`")

    def score(o: Option):
        modded = bool((o.instance and o.instance.loader) or (o.install and o.version_id != o.version))
        exact = o.version == target
        return (not exact, o.via == "launcher", LAUNCHER_RANK.get(o.source, 9), modded, tuple(-x for x in version_key(o.version or "0")[0]))

    return min(pool, key=score)


def install_targets(found: dict) -> list[str]:
    return ([OFFICIAL] if found["official"] else []) + [launcher.name for launcher in found["launchers"]]


def render_detect(project: Project, found: dict) -> list[str]:
    cfg = read_json(project.server_file) or {}
    target = cfg.get("version")
    out = [f"test server: {cfg.get('platform', '?')} {target}" if target else "test server: not set up"]
    launchers = [OFFICIAL] if found["official"] else []
    launchers += [f"{l.name} ({' '.join(l.command)})" for l in found["launchers"]]
    out.append("launchers: " + (", ".join(launchers) or "none found (set `upl config client.multimc=<path to MultiMC>` if it lives elsewhere)"))
    choices = options(found)
    if not choices:
        out.append("game clients: none found")
    for o in sorted(choices, key=lambda o: (LAUNCHER_RANK.get(o.source, 9), o.via == "launcher")):
        match = "" if not target or o.via == "launcher" else "  ✓ matches server" if o.version == target else "  (needs ViaVersion)"
        out.append(f"  [{o.via}] {o.label}{match}")
    targets = install_targets(found)
    if target and not any(o.version == target for o in choices) and targets:
        out.append(f"no client matches {target}: `upl client launch` will first create a \"{INSTALL_NAME.format(version=target)}\" "
                   f"installation in {targets[0]} (`upl client install --launcher …` to pick another)")
    out.append(f"test bots: {bot_availability()}")
    tester = read_json(project.config_file, {}).get("tester")
    out.append(f"saved choice: tester={tester}" if tester else "saved choice: none (ask the user, then `upl config tester=client|bot|console`)")
    return out


def _state_path(project: Project) -> Path:
    return project.dir / "client.json"


def load_state(project: Project) -> dict:
    state = read_json(_state_path(project))
    if not state:
        raise CliError("no game client launched (`upl client launch`)")
    return state


def save_state(project: Project, state: dict) -> None:
    write_json(_state_path(project), state)


def _allowed(rules: list | None, features: dict) -> bool:
    if not rules:
        return True
    allowed = False
    for rule in rules:
        os_rule = rule.get("os", {})
        if os_rule.get("name") and os_rule["name"] != OS_NAME:
            continue
        if os_rule.get("arch") == "x86" and platform.architecture()[0] == "64bit":
            continue
        if any(features.get(k, False) != v for k, v in rule.get("features", {}).items()):
            continue
        allowed = rule.get("action") == "allow"
    return allowed


def _load_profile(root: Path, version_id: str) -> dict:
    data = read_json(root / "versions" / version_id / f"{version_id}.json")
    if not data:
        raise CliError(f"version {version_id} is not installed in {root}")
    parent_id = data.get("inheritsFrom")
    if not parent_id:
        data.setdefault("jar", version_id)
        return data
    parent = _load_profile(root, parent_id)
    merged = {**parent, **{k: v for k, v in data.items() if k not in ("libraries", "arguments")}}
    merged["libraries"] = data.get("libraries", []) + parent.get("libraries", [])
    merged["arguments"] = {k: data.get("arguments", {}).get(k, []) + parent.get("arguments", {}).get(k, []) for k in ("game", "jvm")}
    merged["jar"] = data.get("jar") or parent.get("jar")
    return merged


def _library_path(lib: dict) -> str:
    artifact = lib.get("downloads", {}).get("artifact")
    if artifact and artifact.get("path"):
        return artifact["path"]
    name, _, ext = lib["name"].partition("@")
    group, artifact_id, version, *classifier = name.split(":")
    suffix = f"-{classifier[0]}" if classifier else ""
    return f"{group.replace('.', '/')}/{artifact_id}/{version}/{artifact_id}-{version}{suffix}.{ext or 'jar'}"


def _classpath(root: Path, profile: dict, natives: Path, features: dict) -> tuple[list[str], list[str]]:
    paths, missing, seen = [], [], set()
    arch = "64" if platform.architecture()[0] == "64bit" else "32"
    for lib in profile.get("libraries", []):
        if not _allowed(lib.get("rules"), features):
            continue
        parts = lib["name"].split("@")[0].split(":")
        key = ":".join(parts[:2] + parts[3:])
        if lib.get("natives"):
            classifier = lib["natives"].get(OS_NAME, "").replace("${arch}", arch)
            info = lib.get("downloads", {}).get("classifiers", {}).get(classifier)
            if info:
                jar = root / "libraries" / info["path"]
                if not jar.exists():
                    missing.append(info["path"])
                    continue
                with zipfile.ZipFile(jar) as z:
                    for member in z.namelist():
                        if not member.startswith("META-INF") and not member.endswith("/"):
                            target = natives / Path(member).name
                            if not target.exists():
                                target.write_bytes(z.read(member))
            if not lib.get("downloads", {}).get("artifact"):
                continue
        if key in seen:
            continue
        seen.add(key)
        path = root / "libraries" / _library_path(lib)
        (paths if path.exists() else missing).append(str(path))
    jar = root / "versions" / profile["jar"] / f"{profile['jar']}.jar"
    (paths if jar.exists() else missing).append(str(jar))
    return paths, missing


def _offline_uuid(name: str) -> str:
    digest = bytearray(hashlib.md5(f"OfflinePlayer:{name}".encode()).digest())
    digest[6] = digest[6] & 0x0F | 0x30
    digest[8] = digest[8] & 0x3F | 0x80
    return uuid.UUID(bytes=bytes(digest)).hex


def _expand(args: list, features: dict, values: dict) -> list[str]:
    out = []
    for arg in args:
        if isinstance(arg, dict):
            if not _allowed(arg.get("rules"), features):
                continue
            value = arg.get("value", [])
            items = value if isinstance(value, list) else [value]
        else:
            items = [arg]
        out += [re.sub(r"\$\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), item) for item in items]
    return out


def _find_java(install: Install, profile: dict, server_cfg: dict) -> str:
    need = profile.get("javaVersion", {}).get("majorVersion", 8)
    component = profile.get("javaVersion", {}).get("component", "")
    exe = "java.exe" if os.name == "nt" else "java"
    candidates = []
    roots = [install.root / "runtime", install.root / "java", install.root.parent / "java_versions"]
    if os.name == "nt":
        roots.append(_local_appdata() / "Packages" / "Microsoft.4297127D64EC6_8wekyb3d8bbwe" / "LocalCache" / "Local" / "runtime")
    for base in roots:
        if base.is_dir():
            candidates += sorted(base.glob(f"{component}/**/bin/{exe}")) if component else []
            candidates += sorted(base.glob(f"*/bin/{exe}")) + sorted(base.glob(f"*/*/*/bin/{exe}"))
    for extra in (server_cfg.get("java"), os.environ.get("JAVA_HOME") and str(Path(os.environ["JAVA_HOME"]) / "bin" / exe), which("java")):
        if extra:
            candidates.append(Path(extra))
    seen, fallback = set(), None
    for candidate in candidates:
        if str(candidate) in seen or not Path(candidate).exists():
            continue
        seen.add(str(candidate))
        major = java_major(str(candidate))
        if major == need:
            return str(candidate)
        if major and major > need and fallback is None and need >= 17:
            fallback = str(candidate)
    if fallback:
        return fallback
    raise CliError(f"Java {need} not found for this Minecraft version (launch it once from your launcher to install its runtime)")


def _write_options(path: Path, overrides: dict) -> None:
    lines = read_text(path).splitlines()
    keys = {line.split(":", 1)[0]: i for i, line in enumerate(lines) if ":" in line}
    for key, value in overrides.items():
        if key in keys:
            lines[keys[key]] = f"{key}:{value}"
        else:
            lines.append(f"{key}:{value}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _quote_argfile(arg: str) -> str:
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _launch_direct(cfg: dict, option: Option, name: str, size: tuple[int, int], memory: str) -> dict:
    """`cfg` carries the address to join ("port") and the server's Java as a fallback runtime ("java")."""
    install, version_id = option.install, option.version_id
    profile = _load_profile(install.root, version_id)
    game_dir = GAME_HOME / "game"
    natives = GAME_HOME / "natives" / version_id
    natives.mkdir(parents=True, exist_ok=True)
    arguments = profile.get("arguments", {})
    quick_play = any("quickPlayMultiplayer" in str(a) for a in arguments.get("game", []))
    features = {"has_custom_resolution": True, "is_quick_play_multiplayer": quick_play}
    classpath, missing = _classpath(install.root, profile, natives, features)
    if missing:
        raise CliError(f"{len(missing)} game files missing for {version_id} (e.g. {Path(missing[0]).name}); "
                       f"start this version once from {install.launcher} so it downloads them")
    java = _find_java(install, profile, cfg)
    address = f"127.0.0.1:{cfg['port']}"
    values = {
        "auth_player_name": name, "version_name": version_id, "game_directory": str(game_dir),
        "assets_root": str(install.root / "assets"), "game_assets": str(install.root / "assets"),
        "assets_index_name": profile.get("assetIndex", {}).get("id") or profile.get("assets", "legacy"),
        "auth_uuid": _offline_uuid(name), "auth_access_token": "0", "auth_session": "0", "clientid": "0", "auth_xuid": "0",
        "user_type": "legacy" if "minecraftArguments" in profile else "msa", "version_type": profile.get("type", "release"),
        "natives_directory": str(natives), "launcher_name": "universal-plugins", "launcher_version": __version__,
        "classpath": os.pathsep.join(classpath), "classpath_separator": os.pathsep,
        "library_directory": str(install.root / "libraries"), "resolution_width": str(size[0]),
        "resolution_height": str(size[1]), "quickPlayMultiplayer": address, "user_properties": "{}",
    }
    if arguments.get("jvm"):
        jvm = _expand(arguments["jvm"], features, values)
    else:
        jvm = [f"-Djava.library.path={natives}", "-cp", values["classpath"]]
    if arguments.get("game"):
        game = _expand(arguments["game"], features, values)
    else:
        game = _expand(profile.get("minecraftArguments", "").split(), features, values) + ["--width", str(size[0]), "--height", str(size[1])]
    if not quick_play:
        game += ["--server", "127.0.0.1", "--port", str(cfg["port"])]
    args = [f"-Xmx{memory}", *jvm, profile["mainClass"], *game]
    _write_options(game_dir / "options.txt", GAME_OPTIONS)
    if (java_major(java) or 8) >= 9:
        argfile = GAME_HOME / "launch.args"
        argfile.write_text("\n".join(_quote_argfile(a) for a in args) + "\n", encoding="utf-8")
        command = [java, f"@{argfile}"]
    else:
        command = [java, *args]
    stdout = GAME_HOME / "stdout.log"
    pid = spawn_detached(command, game_dir, stdout)
    return {"via": "direct", "pid": pid, "name": name, "version": version_id, "game_dir": str(game_dir),
            "stdout": str(stdout), "java": java}


def _launch_instance(cfg: dict, inst: Instance, account: str | None) -> dict:
    options_file = inst.game_dir / "options.txt"
    if options_file.exists():
        _write_options(options_file, {"pauseOnLostFocus": "false"})
    command = inst.launcher.command + ["--launch", inst.id, "--server", f"127.0.0.1:{cfg['port']}"]
    command += ["--profile", account] if account else []
    spawn_detached(command, GAME_HOME, GAME_HOME / "launcher.log")
    return {"via": VIA_KEYS[inst.launcher.name], "pid": None, "name": None, "version": inst.version,
            "game_dir": str(inst.game_dir), "instance": inst.id}


def _launch_manual(command: list[str], game_dir: Path) -> dict:
    subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"via": "launcher", "pid": None, "name": None, "version": None, "game_dir": str(game_dir)}


def _launcher_running() -> bool:
    if os.name != "nt":
        return False
    tasks = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True).stdout.lower()
    return any(f'"{exe}"' in tasks for exe in ("minecraftlauncher.exe", "minecraft.exe"))


def _install_official(version: str) -> tuple[list[str], Option]:
    root = official_root()
    name = INSTALL_NAME.format(version=version)
    key = INSTALL_ID.format(version=version)
    game_dir = root / "universal-plugins"
    files = [p for p in (root / "launcher_profiles.json", root / "launcher_profiles_microsoft_store.json") if p.exists()]
    changed = []
    for path in files or [root / "launcher_profiles.json"]:
        data = read_json(path) if path.exists() else {"profiles": {}, "version": 3}
        if not isinstance(data, dict):
            raise CliError(f"cannot parse {path}; not touching it")
        profiles = data.setdefault("profiles", {})
        if key in profiles:
            continue
        if path.exists():
            backup = path.with_name(path.name + ".upl-backup")
            if not backup.exists():
                shutil.copy2(path, backup)
        now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        profiles[key] = {"name": name, "type": "custom", "lastVersionId": version, "gameDir": str(game_dir),
                         "icon": "Grass", "created": now, "lastUsed": now}
        write_json(path, data)
        changed.append(path.name)
    _write_options(game_dir / "options.txt", GAME_OPTIONS)
    lines = [f"created installation \"{name}\" in the Minecraft Launcher ({', '.join(changed)}, backup *.upl-backup)" if changed
             else f"installation \"{name}\" already exists in the Minecraft Launcher"]
    if changed and _launcher_running():
        lines.append("the launcher is open: restart it so the new installation appears")
    return lines, Option("launcher", OFFICIAL, version, f"official Minecraft Launcher, installation \"{name}\"", game_dir=game_dir)


def _install_instance(launcher: InstanceLauncher, version: str, java: str | None) -> tuple[list[str], Option]:
    key = INSTALL_ID.format(version=version)
    name = INSTALL_NAME.format(version=version)
    directory = launcher.instances_dir / key
    if (directory / "mmc-pack.json").exists():
        lines = [f"instance \"{name}\" already exists in {launcher.name}"]
    else:
        directory.mkdir(parents=True, exist_ok=True)
        settings = ["InstanceType=OneSix", f"name={name}", "iconKey=default"]
        if java:
            settings += ["OverrideJavaLocation=true", f"JavaPath={Path(java).as_posix()}"]
        (directory / "instance.cfg").write_text("\n".join(settings) + "\n", encoding="utf-8")
        write_json(directory / "mmc-pack.json",
                   {"components": [{"uid": "net.minecraft", "version": version, "important": True}], "formatVersion": 1})
        lines = [f"created instance \"{name}\" in {launcher.name} ({directory}); the launcher downloads {version} on first start"]
    game_dir = _game_dir(directory)
    _write_options(game_dir / "options.txt", GAME_OPTIONS)
    instance = Instance(launcher, key, name, version, None, game_dir)
    label = f"{launcher.name} instance \"{name}\" ({version}), your account"
    return lines, Option(VIA_KEYS[launcher.name], launcher.name, version, label, instance=instance)


INSTALL_KEYS = {"official": OFFICIAL, "launcher": OFFICIAL, "multimc": "MultiMC", "prism": "Prism Launcher"}


def install(cfg: dict, found: dict, where: str | None, version: str) -> tuple[list[str], Option]:
    targets = install_targets(found)
    if not targets:
        raise CliError("no launcher that can add a version was found (Minecraft Launcher, MultiMC or Prism Launcher)")
    chosen = INSTALL_KEYS.get(where, where) if where else targets[0]
    if chosen not in targets:
        raise CliError(f"{chosen} not found; available: {', '.join(targets)}")
    if chosen == OFFICIAL:
        return _install_official(version)
    launcher = next(l for l in found["launchers"] if l.name == chosen)
    return _install_instance(launcher, version, cfg.get("java") if version == cfg.get("version") else None)


def install_client(project: Project, where: str | None, version: str | None) -> list[str]:
    cfg = server.load(project)
    found = detect(read_json(project.config_file, {}))
    lines, _ = install(cfg, found, where, version or cfg["version"])
    return lines


def _plugin_names(project: Project, name: str) -> set[str]:
    try:
        cfg = server.load(project, name)
    except CliError:
        return set()
    return {p.name.lower().split("-")[0] for p in (server.directory(project, cfg) / "plugins").glob("*.jar")}


def _needs_via(project: Project, route: dict, target: str, client_version: str) -> str | None:
    if not client_version or client_version == target:
        return None
    need = ["viaversion"] if version_key(client_version) > version_key(target) else ["viaversion", "viabackwards"]
    if route["proxy"] and all(n in _plugin_names(project, route["proxy"]) for n in need):
        return None
    backends = [route["target"]] if not route["proxy"] else [n for n in route["watch"] if n != route["proxy"]]
    missing = [n for n in need if any(n not in _plugin_names(project, b) for b in backends)]
    if not missing:
        return None
    where = "" if backends == [server.MAIN] else f"-S {route['proxy'] or backends[0]} "
    return (f"client {client_version} ≠ server {target}: run `upl {where}server addplugin {' '.join(missing)}` and restart first "
            f"(on a network, adding them to the proxy covers every backend), or `upl client install` to add the matching version to a launcher")


def launch(project: Project, via: str | None, version: str | None, instance: str | None, name: str | None,
           account: str | None, op: bool, size: tuple[int, int], memory: str, timeout: int, install_missing: bool = True,
           wait: bool = True) -> list[str]:
    route = server.route(project)
    cfg = server.load(project, route["target"] or route["land"])
    previous = read_json(_state_path(project))
    if previous and _window(previous, required=False):
        return ["game client already running; `upl client stop` first or keep using it"]
    prefs = read_json(project.config_file, {})
    found = detect(prefs)
    target = cfg["version"]
    via = via or prefs.get("client.via")
    pool = _filter(options(found), via, version or prefs.get("client.version"), instance or prefs.get("client.instance"))
    out, option = [], None
    wants_target = (version or prefs.get("client.version") or target) == target and not (instance or prefs.get("client.instance"))
    if install_missing and wants_target and via != "direct" and not any(o.version == target for o in pool) and install_targets(found):
        lines, option = install(cfg, found, via, target)
        out += lines
        timeout = max(timeout, 600)
    option = option or choose(pool, target)
    problem = _needs_via(project, route, target, option.version)
    if problem:
        raise CliError("\n".join(out + [problem]))
    name = name or prefs.get("client.name") or "Tester"
    if op and option.via == "direct":
        server.op_everywhere(project, name, route["watch"])
    GAME_HOME.mkdir(parents=True, exist_ok=True)
    for watched in route["watch"]:
        try:
            watched_cfg = server.load(project, watched)
        except CliError:
            continue
        if server.running(watched_cfg):
            server.new_log_text(project, watched_cfg)
    started = time.time()
    connect = {"port": route["port"], "java": cfg.get("java")}
    if option.via == "direct":
        state = _launch_direct(connect, option, name, size, memory)
    elif option.instance:
        state = _launch_instance(connect, option.instance, account)
    else:
        state = _launch_manual(found["official"], option.game_dir or official_root())
    state.update(started_at=started, log_offset=0, shot=None, watch=route["watch"], proxy=route["proxy"], land=route["land"],
                 target=route["target"], port=route["port"], op=op and option.via != "direct", joined=False)
    save_state(project, state)
    address = f"127.0.0.1:{route['port']}" + (f" (proxy {route['proxy']})" if route["proxy"] else "")
    out.append(f"launching via {option.via}: {option.label} → {address}")
    if option.via == "launcher":
        pick = f"select the \"{INSTALL_NAME.format(version=option.version)}\" installation, " if option.version else ""
        out.append(f"ask the user to {pick}press Play and join Multiplayer → Direct Connection → 127.0.0.1:{route['port']}"
                   + ("; once the launcher has downloaded it, later launches start automatically" if option.version else ""))
        out.append("then run `upl client wait` (waits up to 10 minutes for the player to join)")
        return out
    if not wait:
        return out + ["`upl client wait` waits until the player has joined"]
    try:
        out += _join(project, state, timeout)
    except CliError as e:
        raise CliError("\n".join(out + [str(e)])) from None
    return out


def wait(project: Project, timeout: int) -> list[str]:
    state = load_state(project)
    if state.get("joined"):
        return [f"{state.get('name')} is already in (on {state.get('server')}); `upl client status`"]
    return _join(project, state, timeout)


def _join(project: Project, state: dict, timeout: int) -> list[str]:
    lines = _wait_join(project, state, timeout)
    if state.get("target") and state.get("server") != state["target"]:
        lines += _switch(project, state, state["target"])
    if state.get("op") and state.get("name"):
        server.op_everywhere(project, state["name"], state.get("watch") or [server.selected()])
        lines.append(f"{state['name']} is now operator")
    state["joined"] = True
    save_state(project, state)
    return lines


def _switch(project: Project, state: dict, target: str) -> list[str]:
    _prepare(project)
    d = desktop()
    d.keys(["t"])
    time.sleep(0.25)
    d.type_text(f"/server {target}")
    time.sleep(0.05)
    d.keys(["enter"])
    return [f"> /server {target}"] + _wait_join(project, state, 60, require=target)


def _client_log(state: dict) -> Path:
    return Path(state["game_dir"]) / "logs" / "latest.log"


def _new_client_text(project: Project, state: dict) -> str:
    path = _client_log(state)
    if not path.exists() or path.stat().st_mtime < state["started_at"] - 2:
        return ""
    text, state["log_offset"] = logs.read_from(path, state.get("log_offset", 0))
    save_state(project, state)
    return text


def _crash_hint(state: dict) -> str:
    output = read_text(Path(state["stdout"])) if state.get("stdout") else ""
    report = re.search(r"#@!@# Game crashed! Crash report saved to: #@!@# (.+)", output)
    if report:
        return f"game crashed: {report.group(1).strip()}"
    problems = [l for l in output.splitlines() if re.search(r"Exception|Error|FATAL", l)]
    return "game exited: " + (truncate(" | ".join(problems[-3:]), 600) if problems else truncate(output[-600:], 600))


def _refusal(message: str, name: str | None) -> str | None:
    """A server or proxy log line saying that our player's connection was refused or dropped, else None."""
    for pattern in REFUSED:
        match = pattern.search(message)
        if not match:
            continue
        who = match.group("who")
        anonymous = "/" in who or "GameProfile" in who or who[:1].isdigit()
        if not name or anonymous or re.search(rf"\b{re.escape(name)}\b", who, re.I):
            return match.group("why").strip()
    return None


def _failure(project: Project, state: dict, message: str, chunks: dict[str, list[str]]) -> CliError:
    out = [message] + _join_tail(project, chunks)
    try:
        if _window(state, required=False):
            out += screenshot(project, None, None)
            out.append("the screenshot shows what the game displays (disconnect reason, prompt or loading screen); "
                       "the client is still open: fix the cause, then `upl client stop` and launch again")
    except Exception:
        pass
    return CliError("\n".join(out))


def _wait_join(project: Project, state: dict, timeout: int, require: str | None = None) -> list[str]:
    deadline = time.time() + timeout
    watch = state.get("watch") or [server.selected()]
    chunks: dict[str, list[str]] = {n: [] for n in watch}
    client_problems: list[str] = []
    connecting_at = None
    while time.time() < deadline:
        for name in watch:
            try:
                cfg = server.load(project, name)
            except CliError:
                continue
            if not server.running(cfg):
                continue
            chunk = server.new_log_text(project, cfg)
            if not chunk:
                continue
            chunks[name].append(chunk)
            for entry in logs.parse(chunk):
                reason = _refusal(entry.message, state.get("name"))
                if reason:
                    raise _failure(project, state, f"{state.get('name') or 'the player'} was refused by {name}: {reason}", chunks)
                joined = JOINED.search(entry.message)
                if joined and not server.is_proxy(cfg) and (not state.get("name") or joined.group(1) == state["name"]) \
                        and (not require or name == require):
                    state["name"] = joined.group(1)
                    state["server"] = name
                    save_state(project, state)
                    window = wait_until(lambda: _window(state, required=False), 20, 0.5)
                    size = ""
                    if window:
                        _, _, w, h = desktop().client_rect(window)
                        size = f", window {w}x{h}"
                    where = f" on {name}" if len(watch) > 1 else ""
                    return [f"{state['name']} joined the server{where}{size}"] + _join_tail(project, chunks)
        for line in _new_client_text(project, state).splitlines():
            if CONNECTING.search(line):
                connecting_at = connecting_at or time.time()
            if CLIENT_PROBLEM.search(line) and not CHAT.search(line):
                client_problems.append(line)
        if state.get("pid") and not pid_alive(state["pid"]):
            raise CliError("\n".join([_crash_hint(state)] + _join_tail(project, chunks)))
        if connecting_at and not require and time.time() - connecting_at > STALL_SECONDS:
            hint = f"; client log: {truncate(client_problems[-1], 300)}" if client_problems else ""
            raise _failure(project, state, f"the client started connecting {STALL_SECONDS}s ago but never joined "
                                           f"(refused at the login screen, a resource-pack prompt, or a version mismatch){hint}", chunks)
        time.sleep(0.5)
    hint = f"; client log: {truncate(client_problems[-1], 300)}" if client_problems else ""
    raise _failure(project, state, f"no player joined within {timeout}s{hint} (the client may still be loading or downloading: "
                                   f"`upl client wait` keeps waiting, `upl client shot` shows the screen)", chunks)


def _join_tail(project: Project, chunks: dict[str, list[str]]) -> list[str]:
    out = []
    for name, parts in chunks.items():
        entries = logs.parse("".join(parts))
        lines = logs.summarize(entries, server.packages(project), "WARN", limit=20)
        if lines:
            label = "server log (WARN+ during join):" if len(chunks) == 1 else f"server log [{name}] (WARN+ during join):"
            out += [label] + lines + [f"diagnosis: {h}" for h in logs.diagnose(entries)]
    return out


def _window(state: dict, required: bool = True) -> Window | None:
    if state.get("pid") and not pid_alive(state["pid"]):
        if required:
            raise CliError("game client is not running (`upl client launch`)")
        return None
    windows = desktop().game_windows()
    match = [w for w in windows if state.get("pid") and w.pid == state["pid"]]
    match = match or [w for w in windows if w.title.lower().startswith("minecraft")]
    if not match and required:
        raise CliError("game window not found (still loading, minimized to tray, or closed)")
    return match[0] if match else None


def _options(state: dict) -> dict:
    return dict(l.split(":", 1) for l in read_text(Path(state["game_dir"]) / "options.txt").splitlines() if ":" in l)


def _gui_scale(state: dict, width: int, height: int) -> int:
    try:
        wanted = int(_options(state).get("guiScale", "0"))
    except ValueError:
        wanted = 0
    scale = 1
    while scale != wanted and scale < width and scale < height and width // (scale + 1) >= 320 and height // (scale + 1) >= 240:
        scale += 1
    return scale


def chest_slot_point(slot: int, rows: int, width: int, height: int, scale: int) -> tuple[int, int]:
    gui_w, gui_h = math.ceil(width / scale), math.ceil(height / scale)
    left, top = (gui_w - 176) // 2, (gui_h - (114 + rows * 18)) // 2
    container = rows * 9
    if slot < container:
        x, y = 8 + slot % 9 * 18, 18 + slot // 9 * 18
    elif slot < container + 27:
        k = slot - container
        x, y = 8 + k % 9 * 18, 103 + (rows - 4) * 18 + k // 9 * 18
    elif slot < container + 36:
        x, y = 8 + (slot - container - 27) * 18, 161 + (rows - 4) * 18
    else:
        raise CliError(f"slot {slot} is outside a {rows}-row chest view (0..{container + 35})")
    return (left + x + 8) * scale, (top + y + 8) * scale


def _prepare(project: Project) -> tuple[dict, Window, tuple[int, int, int, int]]:
    state = load_state(project)
    window = _window(state)
    d = desktop()
    d.focus(window)
    return state, window, d.client_rect(window)


def aftermath(project: Project, wait: float, shot: bool) -> list[str]:
    time.sleep(wait)
    state = load_state(project)
    text = _new_client_text(project, state)
    out = [f"[chat] {truncate(m.group(1), 300)}" for line in text.splitlines() if (m := CHAT.search(line))] or ["(no new chat)"]
    out += [f"client: {truncate(line, 200)}" for line in text.splitlines() if CLIENT_PROBLEM.search(line) and not CHAT.search(line)]
    out += server.activity(project, state.get("watch"))
    if shot:
        out += screenshot(project, None, None)
    return out


def chat(project: Project, text: str, wait: float, shot: bool) -> list[str]:
    _prepare(project)
    d = desktop()
    d.keys(["t"])
    time.sleep(0.25)
    d.type_text(text)
    time.sleep(0.05)
    d.keys(["enter"])
    return [f"> {text}"] + aftermath(project, wait, shot)


def press(project: Project, combos: list[str], hold: float, wait: float, shot: bool) -> list[str]:
    _prepare(project)
    d = desktop()
    for combo in combos:
        d.keys(combo.split("+"), hold)
        time.sleep(0.1)
    return [f"pressed {' '.join(combos)}"] + aftermath(project, wait, shot)


def _to_client(state: dict, x: float, y: float) -> tuple[int, int]:
    shot = state.get("shot") or {"x": 0, "y": 0, "step": 1}
    return int(shot["x"] + x * shot["step"]), int(shot["y"] + y * shot["step"])


def click(project: Project, x: float, y: float, right: bool, shift: bool, hover: bool, wait: float, shot: bool) -> list[str]:
    state, _, (left, top, _, _) = _prepare(project)
    cx, cy = _to_client(state, x, y)
    d = desktop()
    if hover:
        d.hover(left + cx, top + cy)
    else:
        d.click(left + cx, top + cy, right, shift)
    return [f"{'hovered' if hover else 'clicked'} at game pixel {cx},{cy}"] + aftermath(project, wait, shot)


def slot(project: Project, number: int, rows: int, right: bool, shift: bool, hover: bool, wait: float, shot: bool) -> list[str]:
    state, _, (left, top, w, h) = _prepare(project)
    scale = _gui_scale(state, w, h)
    cx, cy = chest_slot_point(number, rows, w, h, scale)
    d = desktop()
    if hover:
        d.hover(left + cx, top + cy)
    else:
        d.click(left + cx, top + cy, right, shift)
    return [f"{'hovered' if hover else 'clicked'} slot {number} ({rows}-row chest layout, gui scale {scale})"] + aftermath(project, wait, shot)


def look(project: Project, yaw: float, pitch: float, wait: float, shot: bool) -> list[str]:
    state, _, _ = _prepare(project)
    try:
        sensitivity = float(_options(state).get("mouseSensitivity", "0.5"))
    except ValueError:
        sensitivity = 0.5
    degrees_per_pixel = (sensitivity * 0.6 + 0.2) ** 3 * 8 * 0.15
    desktop().move_relative(round(yaw / degrees_per_pixel), round(pitch / degrees_per_pixel))
    return [f"turned yaw {yaw:+g}°, pitch {pitch:+g}°"] + aftermath(project, wait, shot)


def screenshot(project: Project, scale: float | None, crop: str | None) -> list[str]:
    state = load_state(project)
    d = desktop()
    frame = d.capture(_window(state))
    if crop:
        try:
            cx, cy, cw, ch = (float(v) for v in crop.split(","))
        except ValueError:
            raise CliError("--crop expects x,y,w,h in the coordinates of the previous screenshot") from None
        x, y = _to_client(state, cx, cy)
        step0 = (state.get("shot") or {}).get("step", 1)
        w, h = int(cw * step0), int(ch * step0)
    else:
        x, y, w, h = 0, 0, frame.width, frame.height
    step = max(1, round(1 / scale)) if scale else max(1, math.ceil(w / 1000))
    image = frame.region(x, y, w, h, step)
    shots = project.ensure_dir() / "shots"
    shots.mkdir(exist_ok=True)
    for old in sorted(shots.glob("*.png"), key=lambda f: f.stat().st_mtime)[:-14]:
        old.unlink(missing_ok=True)
    path = shots / f"shot-{time.strftime('%H%M%S')}-{int(time.time() * 1000) % 1000:03d}.png"
    path.write_bytes(image.png())
    state["shot"] = {"x": x, "y": y, "step": step}
    save_state(project, state)
    area = f"crop {x},{y} {w}x{h} of " if crop else ""
    return [f"screenshot {project.rel(path)} ({image.width}x{image.height}, {area}game {frame.width}x{frame.height}, "
            f"1 image px = {step} game px); view it with the Read tool, click/crop coordinates refer to this image"]


def status(project: Project) -> list[str]:
    state = read_json(_state_path(project))
    if not state:
        return ["game client: not launched"]
    window = _window(state, required=False)
    if not window:
        return [f"game client: not running (last: {state['via']} {state.get('version') or ''})"]
    _, _, w, h = desktop().client_rect(window)
    where = f" on {state['server']}" if state.get("server") and len(state.get("watch") or []) > 1 else ""
    joined = "" if state.get("joined", True) else " (not joined yet: `upl client wait`)"
    return [f"game client: {state['via']} {state.get('version') or ''} as {state.get('name') or '?'}{where}, \"{window.title}\" {w}x{h}{joined}"]


def chat_log(project: Project, everything: bool) -> list[str]:
    state = load_state(project)
    text = read_text(_client_log(state)) if everything else _new_client_text(project, state)
    return [f"[chat] {m.group(1)}" for line in text.splitlines() if (m := CHAT.search(line))] or ["(no chat)"]


def stop(project: Project) -> list[str]:
    state = read_json(_state_path(project))
    if not state:
        return ["game client: not launched"]
    window = _window(state, required=False)
    if window:
        desktop().close(window)
    if state.get("pid"):
        if not wait_until(lambda: not pid_alive(state["pid"]), 15):
            kill_tree(state["pid"])
    elif window:
        wait_until(lambda: not _window(state, required=False), 15)
    _state_path(project).unlink(missing_ok=True)
    return ["game client closed"]
