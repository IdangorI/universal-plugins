from __future__ import annotations

import json
import shutil
import socket
import subprocess
import time
from pathlib import Path

from universal_plugins import server
from universal_plugins.project import Project
from universal_plugins.util import (CACHE_DIR, CliError, kill_tree, pid_alive, read_json, read_text, spawn_detached, truncate, wait_until,
                        which, write_json)

BOT_HOME = CACHE_DIR / "bot"
BRIDGE = Path(__file__).parent / "assets" / "bridge.cjs"


def install() -> list[str]:
    npm = which("npm", "npm.cmd")
    if not npm or not which("node", "node.exe"):
        raise CliError("Node.js with npm is required for test bots (https://nodejs.org)")
    BOT_HOME.mkdir(parents=True, exist_ok=True)
    package = BOT_HOME / "package.json"
    if not package.exists():
        package.write_text('{"name": "universal-plugins-bot", "private": true}\n', encoding="utf-8")
    proc = subprocess.run([npm, "install", "mineflayer@latest", "--no-audit", "--no-fund", "--loglevel=error"],
                          cwd=BOT_HOME, capture_output=True, text=True, timeout=900)
    if proc.returncode:
        raise CliError("npm install failed:\n" + (proc.stderr or proc.stdout)[-1500:])
    return [f"mineflayer {_mineflayer_version()} installed in {BOT_HOME}", f"newest protocol it supports: {_supported_latest()}"]


def _mineflayer_version() -> str:
    meta = read_json(BOT_HOME / "node_modules" / "mineflayer" / "package.json") or {}
    return meta.get("version", "?")


def _supported_latest() -> str:
    script = "const m=require('mineflayer');const v=m.testedVersions||m.supportedVersions||[];console.log(v[v.length-1]||'?')"
    proc = subprocess.run([which("node", "node.exe"), "-e", script], cwd=BOT_HOME, capture_output=True, text=True, timeout=60)
    return proc.stdout.strip() or "?"


def _registry(project: Project) -> dict:
    return read_json(project.dir / "bots.json", {})


def _save_registry(project: Project, bots: dict) -> None:
    write_json(project.dir / "bots.json", bots)


def _events(log: Path) -> list[dict]:
    events = []
    for line in read_text(log).splitlines():
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    return events


def start(project: Project, name: str, version: str | None, op: bool, timeout: int = 45) -> list[str]:
    route = server.route(project)
    if not (BOT_HOME / "node_modules" / "mineflayer").exists():
        raise CliError("mineflayer not installed; run `upl bot install`")
    bots = _registry(project)
    if name in bots and pid_alive(bots[name]["pid"]):
        return [f"{name} already connected"]
    bridge = BOT_HOME / "bridge.cjs"
    if not bridge.exists() or bridge.read_bytes() != BRIDGE.read_bytes():
        shutil.copy2(BRIDGE, bridge)
    if op:
        server.op_everywhere(project, name, route["watch"])
    log = project.ensure_dir() / "bots" / f"{name}.log"
    pid = spawn_detached([which("node", "node.exe"), str(bridge), "--host", "127.0.0.1", "--port", str(route["port"]),
                          "--username", name, "--version", version or route.get("version") or "auto"], BOT_HOME, log)

    def outcome():
        for event in _events(log):
            if event["event"] in ("spawn", "kicked", "error", "end"):
                return event
        return None if pid_alive(pid) else {"event": "end", "reason": truncate(read_text(log), 600)}

    result = wait_until(outcome, timeout, 0.3)
    control = next((e["port"] for e in _events(log) if e["event"] == "control"), None)
    if not result or result["event"] != "spawn":
        kill_tree(pid)
        reason = (result or {}).get("reason") or (result or {}).get("message") or f"no spawn within {timeout}s"
        out = [f"{name} failed to join: {reason}"]
        supported = (result or {}).get("supported")
        if supported or "version" in reason.lower() or "protocol" in reason.lower():
            out.append(f"mineflayer supports up to {supported[-1] if supported else _supported_latest()}; install ViaVersion + ViaBackwards "
                       "(`upl server addplugin viaversion` and `viabackwards`), restart, then `upl bot start NAME --version <supported>`")
        return out
    bots[name] = {"pid": pid, "control": control, "log": project.rel(log), "watch": route["watch"]}
    _save_registry(project, bots)
    out = [f"{name} joined (protocol {result.get('version')}){' as operator' if op else ''}" +
           (f" through proxy {route['proxy']}, landed on {route['land']}" if route["proxy"] else "")]
    if route["proxy"] and route["target"] and route["target"] != route["land"]:
        out += switch(project, name, route["target"])
    return out + render_state(request(project, name, {"op": "state"}))


def switch(project: Project, name: str, target: str, timeout: int = 30) -> list[str]:
    """Move a bot to another backend of the network with Velocity's /server command."""
    cfg = server.load(project, target)
    server.new_log_text(project, cfg)
    request(project, name, {"op": "chat", "text": f"/server {target}"})
    deadline = time.time() + timeout
    while time.time() < deadline:
        for line in server.new_log_text(project, cfg).splitlines():
            if f"{name} joined the game" in line:
                return [f"> /server {target}", f"{name} moved to {target}"]
        time.sleep(0.3)
    messages = render_messages(request(project, name, {"op": "messages"}))
    raise CliError("\n".join([f"{name} did not arrive on {target} within {timeout}s after /server {target}"] + messages +
                             server.activity(project, _registry(project).get(name, {}).get("watch"))))


def request(project: Project, name: str, payload: dict, timeout: float = 20) -> dict | list:
    bot = _registry(project).get(name)
    if not bot or not pid_alive(bot["pid"]):
        raise CliError(f"bot {name} is not connected (`upl bot start {name}`)")
    try:
        with socket.create_connection(("127.0.0.1", bot["control"]), timeout=timeout) as sock:
            sock.sendall((json.dumps(payload) + "\n").encode())
            data = b""
            while chunk := sock.recv(65536):
                data += chunk
    except OSError as e:
        raise CliError(f"bot {name} control channel failed: {e}") from None
    reply = json.loads(data.decode("utf-8", "replace") or "{}")
    if not reply.get("ok"):
        raise CliError(f"{name}: {reply.get('error', 'no reply')}")
    return reply["result"]


def act(project: Project, name: str, payload: dict, wait: float) -> list[str]:
    result = request(project, name, payload)
    time.sleep(wait)
    out = [f"> {payload['text']}"] if payload["op"] == "chat" else [f"{payload['op']}: {json.dumps(result, ensure_ascii=False)}"]
    out += render_messages(request(project, name, {"op": "messages"}))
    state = request(project, name, {"op": "state"})
    if state.get("window"):
        out += render_window(state["window"])
    out += server.activity(project, _registry(project).get(name, {}).get("watch"))
    return out


def render_messages(messages: list[dict]) -> list[str]:
    return [f"[{m['type']}] {truncate(m['text'], 300)}" for m in messages] or ["(no new messages)"]


def render_window(window: dict) -> list[str]:
    out = [f'window "{window["title"]}" type={window["type"]} size={window["size"]}:']
    for it in window["slots"]:
        label = f' "{it["display"]}"' if it.get("display") else ""
        lore = f" lore: {' / '.join(it['lore'])[:160]}" if it.get("lore") else ""
        out.append(f"  {it['slot']}: {it['name']} ×{it['count']}{label}{lore}")
    return out


def render_state(s: dict) -> list[str]:
    pos = s.get("position") or {}
    held = s.get("held") or {}
    out = [f"{s['username']} @ {s.get('dimension')} {pos.get('x')} {pos.get('y')} {pos.get('z')} · {s.get('gameMode')} · "
           f"hp {s.get('health')} food {s.get('food')} lvl {s.get('level')} · held {held.get('display') or held.get('name') or 'nothing'}"]
    if s.get("inventory"):
        out.append("inventory: " + ", ".join(f"{i['slot']}:{i.get('display') or i['name']}×{i['count']}" for i in s["inventory"]))
    if s.get("effects"):
        out.append("effects: " + ", ".join(s["effects"]))
    out.append("players online: " + ", ".join(s.get("players", [])))
    if s.get("window"):
        out += render_window(s["window"])
    return out


def stop(project: Project, name: str | None) -> list[str]:
    bots = _registry(project)
    names = [name] if name else list(bots)
    out = []
    for n in names:
        bot = bots.pop(n, None)
        if not bot:
            out.append(f"{n}: unknown")
            continue
        if pid_alive(bot["pid"]):
            try:
                request(project, n, {"op": "quit"}, timeout=5)
            except CliError:
                pass
            if not wait_until(lambda: not pid_alive(bot["pid"]), 5):
                kill_tree(bot["pid"])
        out.append(f"{n}: disconnected")
    _save_registry(project, bots)
    return out or ["no bots"]


def listing(project: Project) -> list[str]:
    bots = _registry(project)
    return [f"{n}: {'connected' if pid_alive(b['pid']) else 'gone'} (log {b['log']})" for n, b in bots.items()] or ["no bots"]
