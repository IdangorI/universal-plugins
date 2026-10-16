from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

from universal_plugins import __version__, agent, bot, build, client, logs, scanner, server, versions
from universal_plugins.project import Project, pending_changes, save_snapshot
from universal_plugins.util import CliError, ago, read_json, read_text, stamp, write_json


def cmd_scan(p: Project, a) -> list[str]:
    data = scanner.scan(p, changed_only=a.changed)
    if a.full:
        return [read_text(p.facts)]
    return [scanner.render(data, limit=a.limit), f"(full report: .universal-plugins/facts.md · scan took {data['duration']}s)"]


def cmd_deps(p: Project, a) -> list[str]:
    scan = read_json(p.scan_file) or scanner.scan(p)
    return [versions.render_report(versions.check_dependencies(p, scan, a.refresh))]


def cmd_versions(p: Project, a) -> list[str]:
    out = []
    for entry in versions.fill_versions(a.platform, ttl=1800)[: a.limit]:
        status = entry.get("support", {}).get("status", "?")
        java = entry.get("java", {}).get("version", {}).get("minimum", "?")
        out.append(f"{entry['id']}: {status.lower()}, Java {java}+, {len(entry.get('builds', []))} builds")
    return out


def cmd_analysis(p: Project, a) -> list[str]:
    if a.action == "init":
        if p.analysis.exists():
            return [f"{p.rel(p.analysis)} already exists"]
        p.ensure_dir()
        template = (Path(__file__).parent / "assets" / "ANALYSIS.template.md").read_text(encoding="utf-8")
        p.analysis.write_text(template.replace("{name}", p.root.name), encoding="utf-8")
        return [f"created {p.rel(p.analysis)}"]
    if a.action == "snapshot":
        state = save_snapshot(p)
        return [f"snapshot saved: {len(state['files'])} files tracked at {stamp(state['snapshot_at'])}"]
    out = []
    if p.analysis.exists():
        out.append(f"analysis: {p.rel(p.analysis)} ({p.analysis.stat().st_size // 1024 + 1} KiB, edited {ago(p.analysis.stat().st_mtime)})")
    else:
        out.append("analysis: missing (`upl analysis init`)")
    scan = read_json(p.scan_file)
    out.append(f"facts: scanned {ago(scan['scanned_at'])}" if scan else "facts: never scanned (`upl scan`)")
    state, diff = pending_changes(p)
    if state is None:
        out.append("snapshot: none; run `upl analysis snapshot` after writing the analysis")
        return out
    total = sum(len(v) for v in diff.values())
    out.append(f"snapshot: {stamp(state['snapshot_at'])} ({ago(state['snapshot_at'])}) · {'up to date' if not total else f'{total} files changed'}")
    for tag, key in (("M", "modified"), ("A", "added"), ("D", "removed")):
        for rel in diff[key][: a.limit]:
            out.append(f"  {tag} {rel}")
        if len(diff[key]) > a.limit:
            out.append(f"  … {len(diff[key]) - a.limit} more {key}")
    return out


def cmd_build(p: Project, a) -> list[str]:
    scan = read_json(p.scan_file)
    command = build.build_command(p, a.task, a.lint, a.skip_tests, a.clean, scan)
    result = build.run_build(p, command, a.timeout)
    return [build.render(p, result, build.parse_output(p, result["output"]))]


def _all(p: Project, a) -> list[str] | None:
    """The server names `-S all` stands for, or None when a single server is targeted."""
    if getattr(a, "server_name", None) != "all":
        return None
    names = server.names(p)
    if not names:
        raise CliError("no servers configured (`upl server setup`)")
    return names


def _each(p: Project, targets: list[str], fn) -> list[str]:
    out = []
    for name in targets:
        with server.using(name):
            try:
                lines = fn()
            except CliError as e:
                lines = [f"error: {e}"]
        out += [f"== {name} =="] + lines
    return out


def cmd_server(p: Project, a) -> list[str]:
    action = a.action
    targets = _all(p, a)
    if action == "list":
        return server.listing(p)
    if action == "remove":
        return server.remove(p, a.name, a.files)
    if targets is not None:
        if action == "start":
            return server.start_many(p, targets, a.timeout)
        if action == "stop":
            return server.stop_many(p, targets)
        if action == "restart":
            return server.stop_many(p, targets) + server.start_many(p, targets, a.timeout)
        if action == "deploy":
            return server.deploy_many(p, targets, a.jar, a.build, not a.no_restart)
        if action == "status":
            return _each(p, targets, lambda: server.status(p))
        if action == "addplugin":
            return _each(p, targets, lambda: [line for spec in a.specs for line in server.add_plugin(p, spec)])
        raise CliError(f"`server {action}` works on one server at a time; pick it with -S NAME")
    if action == "setup":
        return server.setup(p, a.platform, a.version, a.channel, a.port, a.rcon_port, a.memory, a.java, a.accept_eula, a.force)
    if action == "start":
        return server.start(p, wait=not a.no_wait, timeout=a.timeout)
    if action == "stop":
        return server.stop(p)
    if action == "restart":
        return server.stop(p) + server.start(p, timeout=a.timeout)
    if action == "status":
        return server.status(p)
    if action == "deploy":
        return server.deploy(p, a.jar, a.build, not a.no_restart)
    if action == "addplugin":
        return [line for spec in a.specs for line in server.add_plugin(p, spec)]
    if action == "props":
        return server.properties(p, a.assignments)
    if action == "reset-world":
        return server.reset_world(p)
    raise CliError(f"unknown server action {action}")


def cmd_network(p: Project, a) -> list[str]:
    if a.action == "setup":
        backends = [n.strip() for n in a.servers.split(",") if n.strip()] if a.servers else None
        for name in backends or []:
            server.select(name)
        server.select(None)
        return server.network_setup(p, backends, a.proxy, a.port, a.forwarding, a.version, a.memory, a.backend_memory, a.java,
                                    a.accept_eula)
    if a.action == "status":
        return server.network_status(p)
    members = server.network_members(p)
    if a.action == "start":
        return server.start_many(p, members, a.timeout)
    if a.action == "stop":
        return server.stop_many(p, members)
    if a.action == "restart":
        return server.stop_many(p, members) + server.start_many(p, members, a.timeout)
    raise CliError(f"unknown network action {a.action}")


def cmd_cmd(p: Project, a) -> list[str]:
    targets = _all(p, a)
    if targets is not None:
        running = [n for n in targets if not server.is_proxy(server.load(p, n)) and server.running(server.load(p, n))]
        if not running:
            raise CliError("no Paper/Folia server is running")
        a.server_name = None
        return _each(p, running, lambda: cmd_cmd(p, a))
    cfg = server.load(p)
    if not server.running(cfg):
        raise CliError("test server is not running (`upl server start`)")
    server.new_log_text(p, cfg)
    out = []
    with server.rcon(cfg) as r:
        for command in a.commands:
            response = r.command(command.lstrip("/"))
            out.append(f"> {command}")
            out += [f"  {line}" for line in response.splitlines()] or ["  (no response)"]
    time.sleep(a.wait)
    entries = logs.parse(server.new_log_text(p, cfg))
    lines = logs.summarize(entries, server.packages(p), a.level, limit=a.limit)
    if lines:
        out.append(f"server log (+{len(entries)} entries):")
        out += lines
    out += [f"diagnosis: {h}" for h in logs.diagnose(entries)]
    out += agent.recent(p, server.load(p))
    return out


def cmd_logs(p: Project, a) -> list[str]:
    targets = _all(p, a)
    if targets is not None:
        a.server_name = None
        return _each(p, targets, lambda: cmd_logs(p, a))
    cfg = server.load(p)
    path, _ = server.current_log(p, cfg)
    if a.tail:
        lines = read_text(path).splitlines()[-a.tail:]
        return lines if a.raw else logs.summarize(logs.parse("\n".join(lines)), server.packages(p), a.level or "INFO", a.grep, a.plugin, a.limit)
    if a.all:
        text = read_text(path)
        if not a.peek:
            server.set_cursor_to_end(p, cfg)
    else:
        text = server.new_log_text(p, cfg, advance=not a.peek)
    entries = logs.parse(text)
    if a.raw:
        return [l for l in text.splitlines() if not a.grep or re.search(a.grep, l, re.I)][-a.limit:]
    level = a.level or ("WARN" if a.all else "INFO")
    out = logs.summarize(entries, server.packages(p), level, a.grep, a.plugin, a.limit)
    out = out or [f"(no {'new ' if not a.all else ''}log entries at {level}+)"]
    out += [f"diagnosis: {h}" for h in logs.diagnose(entries)]
    if not server.running(cfg):
        out.append("note: server is not running")
    return out


def cmd_wait(p: Project, a) -> list[str]:
    cfg = server.load(p)
    pattern = re.compile(a.pattern, re.I)
    seen = []
    deadline = time.time() + a.timeout
    while time.time() < deadline:
        chunk = server.new_log_text(p, cfg)
        seen.append(chunk)
        match = next((l for l in chunk.splitlines() if pattern.search(l)), None)
        if match:
            return [f"matched: {match.strip()}"]
        if not server.running(cfg):
            break
        time.sleep(0.3)
    entries = logs.parse("".join(seen))
    raise CliError("\n".join([f"pattern not seen within {a.timeout}s"] + logs.summarize(entries, server.packages(p), "WARN", limit=30)))


def cmd_bot(p: Project, a) -> list[str]:
    action = a.action
    if action == "install":
        return bot.install()
    if action == "start":
        return bot.start(p, a.name, a.version, a.op)
    if action == "stop":
        return bot.stop(p, a.name)
    if action == "list":
        return bot.listing(p)
    if action == "switch":
        return bot.switch(p, a.name, a.target)
    if action == "state":
        return bot.render_state(bot.request(p, a.name, {"op": "state"}))
    if action == "messages":
        return bot.render_messages(bot.request(p, a.name, {"op": "messages", "all": a.all}))
    payloads = {
        "chat": lambda: {"op": "chat", "text": " ".join(a.text)},
        "click": lambda: {"op": "click", "slot": a.slot, "button": 1 if a.right else 0, "mode": 1 if a.shift else 0},
        "close": lambda: {"op": "close"},
        "hotbar": lambda: {"op": "hotbar", "slot": a.slot},
        "use": lambda: {"op": "use"},
        "use-block": lambda: {"op": "useBlock"},
        "attack": lambda: {"op": "attack"},
        "look": lambda: {"op": "look", "x": a.x, "y": a.y, "z": a.z},
    }
    return bot.act(p, a.name, payloads[action](), a.wait)


def cmd_client(p: Project, a) -> list[str]:
    action = a.action
    if action == "detect":
        return client.render_detect(p, client.detect(read_json(p.config_file, {})))
    if action == "install":
        return client.install_client(p, a.launcher, a.version)
    if action == "launch":
        return client.launch(p, a.via, a.version, a.instance, a.name, a.account, a.op, (a.width, a.height), a.memory, a.timeout,
                             not a.no_install, not a.no_wait)
    if action == "wait":
        return client.wait(p, a.timeout)
    if action == "status":
        return client.status(p)
    if action == "stop":
        return client.stop(p)
    if action == "shot":
        return client.screenshot(p, a.scale, a.crop)
    if action == "chatlog":
        return client.chat_log(p, a.all)
    if action == "chat":
        return client.chat(p, " ".join(a.text), a.wait, a.shot)
    if action == "key":
        return client.press(p, a.keys, a.hold, a.wait, a.shot)
    if action == "click":
        return client.click(p, a.x, a.y, a.right, a.shift, a.hover, a.wait, a.shot)
    if action == "slot":
        return client.slot(p, a.slot, a.rows, a.right, a.shift, a.hover, a.wait, a.shot)
    if action == "look":
        return client.look(p, a.yaw, a.pitch, a.wait, a.shot)
    raise CliError(f"unknown client action {action}")


def cmd_agent(p: Project, a) -> list[str]:
    return agent.command(p, a)


CONFIG_KEYS = {"tester": ("client", "bot", "console"), "client.via": ("direct", "launcher", "multimc", "prism"),
               "client.version": None, "client.instance": None, "client.name": None, "client.multimc": None, "client.prism": None,
               "agent": ("on", "off"), "agent.trace": ("on", "off")}


def cmd_config(p: Project, a) -> list[str]:
    cfg = read_json(p.config_file, {})
    for item in a.assignments:
        key, sep, value = item.partition("=")
        if key not in CONFIG_KEYS:
            raise CliError(f"unknown key {key}; known: {', '.join(CONFIG_KEYS)}")
        if not sep:
            return [f"{key}={cfg.get(key, '')}"]
        if value and CONFIG_KEYS[key] and value not in CONFIG_KEYS[key]:
            raise CliError(f"{key} must be one of {', '.join(CONFIG_KEYS[key])}")
        if value:
            cfg[key] = value
        else:
            cfg.pop(key, None)
    if a.assignments:
        p.ensure_dir()
        write_json(p.config_file, cfg)
    return [f"{k}={v}" for k, v in cfg.items()] or ["(no settings)"]


def cmd_hook(p: Project, a) -> list[str]:
    try:
        if not p.is_minecraft():
            return []
        lines = []
        if p.analysis.exists():
            state, diff = pending_changes(p)
            changed = [] if not diff else diff["modified"] + diff["added"] + diff["removed"]
            if state is None:
                freshness = "no snapshot, freshness unknown"
            elif changed:
                names = ", ".join(Path(c).name for c in changed[:8]) + (" …" if len(changed) > 8 else "")
                freshness = f"{len(changed)} files changed since {stamp(state['snapshot_at'])}: {names}"
            else:
                freshness = f"up to date (snapshot {stamp(state['snapshot_at'])})"
            lines.append(f"[universal-plugins] Minecraft plugin project with cached analysis at .universal-plugins/ANALYSIS.md ({freshness}). "
                         "Read it (and .universal-plugins/facts.md if needed) before exploring code; keep its conventions. "
                         "If files changed, refresh only the affected sections via the universal-plugins:analyze skill.")
        else:
            lines.append("[universal-plugins] Minecraft plugin project without cached analysis. Before broad code exploration, "
                         "run the universal-plugins:analyze skill once; it writes .universal-plugins/ANALYSIS.md for reuse across sessions.")
        cfgs = server.configs(p)
        if len(cfgs) == 1:
            cfg = cfgs[0]
            state = "running" if server.running(cfg) else "stopped"
            lines.append(f"[universal-plugins] Test server ({cfg['platform']} {cfg['version']}) is {state}; use the universal-plugins:server skill (`upl ...`) to build, deploy and debug.")
        elif cfgs:
            summary = ", ".join(f"{c['name']} ({c['platform']} {'running' if server.running(c) else 'stopped'})" for c in cfgs)
            lines.append(f"[universal-plugins] Test servers: {summary}; target one with `upl -S NAME ...` (universal-plugins:server skill).")
        return lines
    except Exception:
        return []


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="upl", description="Minecraft plugin analysis and test-server toolkit")
    root.add_argument("--version", action="version", version=f"upl {__version__}")
    root.add_argument("-C", "--project", help="project directory (default: detected from cwd)")
    root.add_argument("-S", "--server", dest="server_name", metavar="NAME",
                      help="target server (default: main, or $UPL_SERVER); `all` for every server where supported")
    target = argparse.ArgumentParser(add_help=False)
    target.add_argument("-S", "--server", dest="server_name", metavar="NAME", default=argparse.SUPPRESS,
                        help="target server (default: main); `all` for every server where supported")
    sub = root.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scan", help="static facts + bug/vulnerability findings → .universal-plugins/facts.md")
    s.add_argument("--changed", action="store_true", help="only show findings in files changed since the snapshot")
    s.add_argument("--full", action="store_true", help="print every finding")
    s.add_argument("--limit", type=int, default=40)
    s.set_defaults(fn=cmd_scan)

    s = sub.add_parser("deps", help="compare dependency/plugin versions with live repositories")
    s.add_argument("--refresh", action="store_true")
    s.set_defaults(fn=cmd_deps)

    s = sub.add_parser("versions", help="live Paper/Folia/Velocity versions and Java requirements")
    s.add_argument("platform", nargs="?", default="paper", choices=["paper", "folia", "velocity", "waterfall"])
    s.add_argument("--limit", type=int, default=8)
    s.set_defaults(fn=cmd_versions)

    s = sub.add_parser("analysis", help="cached analysis lifecycle")
    s.add_argument("action", choices=["status", "init", "snapshot"], nargs="?", default="status")
    s.add_argument("--limit", type=int, default=40)
    s.set_defaults(fn=cmd_analysis)

    s = sub.add_parser("build", help="build with condensed errors/deprecations")
    s.add_argument("--lint", action="store_true", help="recompile with deprecation/removal warnings")
    s.add_argument("--skip-tests", action="store_true")
    s.add_argument("--clean", action="store_true")
    s.add_argument("--task", action="append", help="build task/goal (repeatable)")
    s.add_argument("--timeout", type=int, default=1800)
    s.set_defaults(fn=cmd_build)

    s = sub.add_parser("server", help="manage the local test servers (one by default; more with -S NAME)")
    ss = s.add_subparsers(dest="action", required=True)
    x = ss.add_parser("setup", parents=[target])
    x.add_argument("--platform", default="paper", choices=["paper", "folia", "velocity"])
    x.add_argument("--version", default="auto", help="auto (project API version), latest, or an exact version")
    x.add_argument("--channel", default="stable", choices=["stable", "any"])
    x.add_argument("--port", type=int)
    x.add_argument("--rcon-port", type=int)
    x.add_argument("--memory", default="2G")
    x.add_argument("--java")
    x.add_argument("--accept-eula", action="store_true", help="only after the user agreed to the Minecraft EULA")
    x.add_argument("--force", action="store_true", help="re-download the server jar")
    for name in ("start", "restart"):
        x = ss.add_parser(name, parents=[target])
        x.add_argument("--timeout", type=int, default=300)
        x.add_argument("--no-wait", action="store_true")
    ss.add_parser("stop", parents=[target])
    ss.add_parser("status", parents=[target])
    ss.add_parser("list", help="every configured server with its state and role")
    x = ss.add_parser("remove", help="forget a named server (stops it first)")
    x.add_argument("name")
    x.add_argument("--files", action="store_true", help="also delete its folder")
    x = ss.add_parser("deploy", parents=[target])
    x.add_argument("jar", nargs="?")
    x.add_argument("--build", action="store_true", help="build (tests skipped) before deploying")
    x.add_argument("--no-restart", action="store_true")
    x = ss.add_parser("addplugin", parents=[target], help="install plugins: Modrinth/Hangar slug, modrinth:slug, hangar:slug, URL or jar path")
    x.add_argument("specs", nargs="+")
    x = ss.add_parser("props", parents=[target], help="show, read (key) or set (key=value) server.properties")
    x.add_argument("assignments", nargs="*")
    ss.add_parser("reset-world", parents=[target])
    s.set_defaults(fn=cmd_server)

    s = sub.add_parser("network", help="several servers behind a Velocity proxy, for plugins that talk across servers")
    ns = s.add_subparsers(dest="action", required=True)
    x = ns.add_parser("setup", help="create missing backends (copies of main) and a Velocity proxy in front of them")
    x.add_argument("--servers", help="comma-separated backend names, e.g. lobby,game1,game2 (default: every Paper/Folia server)")
    x.add_argument("--proxy", default="proxy", help="name of the proxy server (default proxy)")
    x.add_argument("--port", type=int, help="port players join (default: first free from 25565)")
    x.add_argument("--forwarding", default="legacy", choices=["legacy", "none"],
                   help="legacy = BungeeCord forwarding (spigot.yml bungeecord: true); none = backends also accept direct joins")
    x.add_argument("--version", default="latest", help="Velocity version (default latest)")
    x.add_argument("--memory", default="512M", help="proxy heap")
    x.add_argument("--backend-memory", default="1G", help="heap of newly created backends")
    x.add_argument("--java", help="Java for the proxy (Velocity 4 needs 25+; found automatically when installed)")
    x.add_argument("--accept-eula", action="store_true", help="only after the user agreed to the Minecraft EULA")
    ns.add_parser("status")
    for name in ("start", "restart"):
        x = ns.add_parser(name)
        x.add_argument("--timeout", type=int, default=300)
    ns.add_parser("stop")
    s.set_defaults(fn=cmd_network)

    s = sub.add_parser("cmd", parents=[target], help="run console commands over RCON and show resulting log lines")
    s.add_argument("commands", nargs="+")
    s.add_argument("--wait", type=float, default=1.0)
    s.add_argument("--level", default="INFO")
    s.add_argument("--limit", type=int, default=60)
    s.set_defaults(fn=cmd_cmd)

    s = sub.add_parser("logs", parents=[target], help="condensed server log since the last call")
    s.add_argument("--all", action="store_true", help="whole current log (WARN+ by default)")
    s.add_argument("--level", choices=["INFO", "WARN", "ERROR", "info", "warn", "error"])
    s.add_argument("--grep")
    s.add_argument("--plugin")
    s.add_argument("--tail", type=int)
    s.add_argument("--raw", action="store_true")
    s.add_argument("--peek", action="store_true", help="do not advance the read cursor")
    s.add_argument("--limit", type=int, default=120)
    s.set_defaults(fn=cmd_logs)

    s = sub.add_parser("wait", parents=[target], help="wait for a log line matching a regex")
    s.add_argument("pattern")
    s.add_argument("--timeout", type=float, default=30)
    s.set_defaults(fn=cmd_wait)

    s = sub.add_parser("bot", help="mineflayer test players")
    bs = s.add_subparsers(dest="action", required=True)
    bs.add_parser("install")
    bs.add_parser("list")
    x = bs.add_parser("start", parents=[target], help="join the server (through the proxy on a network, then /server NAME)")
    x.add_argument("name")
    x.add_argument("--version", help="protocol version for mineflayer (default: auto)")
    x.add_argument("--op", action="store_true")
    x = bs.add_parser("stop")
    x.add_argument("name", nargs="?")
    x = bs.add_parser("state")
    x.add_argument("name")
    x = bs.add_parser("messages")
    x.add_argument("name")
    x.add_argument("--all", action="store_true")
    x = bs.add_parser("switch", help="move a bot to another backend of the network (/server TARGET)")
    x.add_argument("name")
    x.add_argument("target")
    for name, extra in (("chat", "text"), ("click", "slot"), ("close", None), ("hotbar", "slot"), ("use", None),
                        ("use-block", None), ("attack", None), ("look", "xyz")):
        x = bs.add_parser(name)
        x.add_argument("name")
        if extra == "text":
            x.add_argument("text", nargs="+")
        elif extra == "slot":
            x.add_argument("slot", type=int)
        elif extra == "xyz":
            for axis in ("x", "y", "z"):
                x.add_argument(axis, type=float)
        if name == "click":
            x.add_argument("--right", action="store_true")
            x.add_argument("--shift", action="store_true")
        x.add_argument("--wait", type=float, default=1.0)
    s.set_defaults(fn=cmd_bot)

    s = sub.add_parser("client", help="real Minecraft client: launch, act, screenshot")
    cs = s.add_subparsers(dest="action", required=True)
    cs.add_parser("detect", help="launchers, installed clients, test bots and the saved tester choice")
    x = cs.add_parser("install", help="add the server's version to a launcher (official, then MultiMC, then Prism)")
    x.add_argument("--launcher", choices=["official", "multimc", "prism"])
    x.add_argument("--version", help="default: the test server version")
    x = cs.add_parser("launch", parents=[target], help="start the game and join the test server (the proxy on a network)")
    x.add_argument("--via", choices=["direct", "launcher", "multimc", "prism"])
    x.add_argument("--no-install", action="store_true", help="never add a matching version to a launcher")
    x.add_argument("--version", help="client version or version id (default: the server version, else nearest)")
    x.add_argument("--instance", help="Prism instance id or name")
    x.add_argument("--name", help="offline player name for direct launches (default Tester)")
    x.add_argument("--account", help="Prism account profile")
    x.add_argument("--op", action="store_true")
    x.add_argument("--width", type=int, default=960)
    x.add_argument("--height", type=int, default=540)
    x.add_argument("--memory", default="2G")
    x.add_argument("--timeout", type=int, default=180)
    x.add_argument("--no-wait", action="store_true", help="return once the game starts; `upl client wait` waits for the join")
    x = cs.add_parser("wait", help="wait until the launched game has joined (after pressing Play in a launcher)")
    x.add_argument("--timeout", type=int, default=600)
    cs.add_parser("status")
    cs.add_parser("stop")
    x = cs.add_parser("shot", help="screenshot of the game window → .universal-plugins/shots/*.png")
    x.add_argument("--scale", type=float, help="0.5 halves the size (default fits ~1000 px wide)")
    x.add_argument("--crop", help="x,y,w,h in the previous screenshot's coordinates")
    x = cs.add_parser("chatlog", help="chat received by the client since the last call")
    x.add_argument("--all", action="store_true")
    for name in ("chat", "key", "click", "slot", "look"):
        x = cs.add_parser(name)
        if name == "chat":
            x.add_argument("text", nargs="+")
        elif name == "key":
            x.add_argument("keys", nargs="+", help="key names or combos, e.g. esc e 1 f3+b")
            x.add_argument("--hold", type=float, default=0.05, help="seconds to hold (e.g. w --hold 2 walks)")
        elif name == "click":
            x.add_argument("x", type=float)
            x.add_argument("y", type=float)
        elif name == "slot":
            x.add_argument("slot", type=int)
            x.add_argument("--rows", type=int, default=3, help="rows of the open chest GUI")
        else:
            x.add_argument("yaw", type=float, help="degrees, positive turns right")
            x.add_argument("pitch", type=float, help="degrees, positive looks down")
        if name in ("click", "slot"):
            x.add_argument("--right", action="store_true")
            x.add_argument("--shift", action="store_true")
            x.add_argument("--hover", action="store_true", help="move the cursor only (tooltips)")
        x.add_argument("--wait", type=float, default=0.8)
        x.add_argument("--shot", action="store_true", help="take a screenshot afterwards")
    s.set_defaults(fn=cmd_client)

    s = sub.add_parser("agent", parents=[target], help="UplAgent on the test server: see live state, events, exceptions; act as players")
    ag = s.add_subparsers(dest="action")
    ag.add_parser("report", help="what is wrong right now: health, disabled plugins, exceptions, cancels, slow listeners (default)")
    ag.add_parser("status", help="TPS, MSPT, memory, worlds, plugins, scheduled tasks")
    ag.add_parser("players")
    for name, helptext in (("player", "location, health, inventory, open GUI, scoreboard, permissions, PDC"),
                           ("gui", "the inventory GUI a player has open: title, holder class, every slot"),
                           ("look", "the block and entity a player is looking at")):
        x = ag.add_parser(name, help=helptext)
        x.add_argument("name")
    x = ag.add_parser("block", help="block state, tile data, container contents, sign lines, PDC")
    x.add_argument("coords", nargs="*", type=float, help="x y z (default: the block --player looks at)")
    x.add_argument("--world")
    x.add_argument("--player")
    x = ag.add_parser("entities", help="entities near a player or point")
    x.add_argument("name", nargs="?", help="player to search around")
    x.add_argument("--at", help="x,y,z instead of a player")
    x.add_argument("--world")
    x.add_argument("--radius", type=float)
    x.add_argument("--type", help="entity type, e.g. zombie")
    x.add_argument("--limit", type=int)
    x = ag.add_parser("world", help="time, weather, changed gamerules, border, counts")
    x.add_argument("world", nargs="?")
    ag.add_parser("plugins")
    x = ag.add_parser("plugin", help="a plugin's listeners (event@priority method), commands, tasks, services, channels, files, listener time")
    x.add_argument("name")
    x = ag.add_parser("config", help="a plugin's in-memory config (whole, a section, or one value)")
    x.add_argument("plugin")
    x.add_argument("path", nargs="?")
    x = ag.add_parser("files", help="list a plugin's data folder or print one of its files")
    x.add_argument("plugin")
    x.add_argument("path", nargs="?")
    x = ag.add_parser("inspect", help="read live plugin state by reflection: TARGET (plugin name, plugin:X, player:X, class:a.b.C, server) + PATH")
    x.add_argument("target")
    x.add_argument("path", nargs="?", help="fields, getters, no-arg methods and [index] steps, e.g. economy.balances[Steve]")
    x.add_argument("--depth", type=int, default=1)
    x.add_argument("--set", help="assign this value to the field PATH ends in (strings, numbers, booleans, enums)")
    for name, helptext in (("events", "what happened: exceptions, cancels (by which listener), slow listeners, commands, GUI clicks, logins"),
                           ("wait", "block until a matching event happens")):
        x = ag.add_parser(name, help=helptext)
        x.add_argument("--type", action="append", help="event type (repeatable): exception, cancelled, slow-listener, command, chat, "
                                                        "gui-open, gui-click, interact, block-break, damage, kick, login, join, quit, plugin-message ...")
        x.add_argument("--grep", help="regex over the event's fields")
        x.add_argument("--player")
        x.add_argument("--since", type=int, help="only events after this id")
        if name == "events":
            x.add_argument("--limit", type=int, default=60)
        else:
            x.add_argument("--timeout", type=float, default=30)
    x = ag.add_parser("perf", help="listener time per plugin/listener/event (from tracing)")
    x.add_argument("--reset", action="store_true")
    x.add_argument("--limit", type=int)
    x = ag.add_parser("threads", help="stack of the server thread (or --filter NAME|all); finds deadlocks and hangs")
    x.add_argument("--filter")
    x.add_argument("--frames", type=int)
    x = ag.add_parser("trace", help="turn listener tracing on/off or set the slow-listener threshold")
    x.add_argument("state", nargs="?", choices=["on", "off"])
    x.add_argument("--slow-ms", type=float)
    x = ag.add_parser("sudo", help="make an online player chat or run a /command exactly as if typed")
    x.add_argument("name")
    x.add_argument("text", nargs="+")
    x.add_argument("--wait", type=float, default=0.8)
    x = ag.add_parser("click", help="fire a synthetic InventoryClickEvent in the player's open GUI (listeners only)")
    x.add_argument("name")
    x.add_argument("slot", type=int)
    x.add_argument("--click", default="left", help="left, right, shift_left, shift_right, middle, number_key, drop, double_click")
    x.add_argument("--key", type=int, help="hotbar key 0-8 for number_key")
    x.add_argument("--wait", type=float, default=0.5)
    x = ag.add_parser("interact", help="fire a synthetic PlayerInteractEvent on what the player looks at (listeners only)")
    x.add_argument("name")
    x.add_argument("--left", action="store_true")
    x.add_argument("--air", action="store_true")
    x.add_argument("--offhand", action="store_true")
    x.add_argument("--wait", type=float, default=0.5)
    x = ag.add_parser("perm", help="give, deny or unset a permission on an online player (attachment)")
    x.add_argument("name")
    x.add_argument("permission")
    x.add_argument("value", nargs="?", default="true", choices=["true", "false", "unset"])
    s.set_defaults(fn=cmd_agent)

    s = sub.add_parser("config", help="project preferences, e.g. tester=client|bot|console, agent=on|off")
    s.add_argument("assignments", nargs="*")
    s.set_defaults(fn=cmd_config)

    s = sub.add_parser("hook")
    s.add_argument("event", choices=["session"])
    s.set_defaults(fn=cmd_hook)
    return root


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = parser().parse_args(argv)
    project = Project.locate(args.project)
    try:
        server.select(getattr(args, "server_name", None))
        lines = args.fn(project, args)
    except CliError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    if lines:
        print("\n".join(lines))
    return 0
