"""Client side of UplAgent, the Kotlin plugin installed on test servers that lets Claude observe and drive them."""

from __future__ import annotations

import json
import shutil
import socket
from pathlib import Path

from universal_plugins import logs, server
from universal_plugins.project import Project
from universal_plugins.util import CliError, read_json, truncate, version_key

JAR = Path(__file__).parent / "assets" / "upl-agent.jar"
JAR_NAME = "upl-agent.jar"
DATA_DIR = "UplAgent"
MIN_VERSION = "1.20"
NOISY = {"interact", "damage", "drop", "teleport", "respawn", "world", "gamemode", "plugin-message", "gui-close"}


def enabled(project: Project) -> bool:
    return read_json(project.config_file, {}).get("agent", "on") != "off"


def supported(cfg: dict) -> bool:
    return cfg.get("platform") in server.BACKENDS and version_key(cfg.get("version") or "0") >= version_key(MIN_VERSION)


def install(project: Project, cfg: dict) -> list[str]:
    """Put the bundled agent jar into the server's plugins folder (or take it out when the agent is turned off)."""
    target = server.directory(project, cfg) / "plugins" / JAR_NAME
    if not enabled(project) or not supported(cfg) or not JAR.exists():
        if target.exists():
            target.unlink()
            return ["agent removed (`upl config agent=on` brings it back)"]
        return []
    if not target.exists() or target.read_bytes() != JAR.read_bytes():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(JAR, target)
        return [f"agent installed ({JAR_NAME}: `upl agent` observes and drives the server; `upl config agent=off` removes it)"]
    return []


def jvm_flags(project: Project) -> list[str]:
    return ["-Dupl.agent.trace=off"] if read_json(project.config_file, {}).get("agent.trace") == "off" else []


def endpoint(project: Project, cfg: dict) -> dict | None:
    path = server.directory(project, cfg) / "plugins" / DATA_DIR / "agent.json"
    info = read_json(path)
    if not info or not server.running(cfg) or path.stat().st_mtime < (cfg.get("started_at") or 0) - 5:
        return None
    return info


def call(project: Project, cfg: dict, op: str, timeout: float = 20, **args) -> dict | list:
    info = endpoint(project, cfg)
    if not info:
        if not server.running(cfg):
            raise CliError(f"server {cfg['name']} is not running")
        if not supported(cfg):
            raise CliError(f"the agent needs a Paper/Folia {MIN_VERSION}+ server ({cfg['name']} is {cfg['platform']} {cfg['version']})")
        if not enabled(project):
            raise CliError("the agent is turned off (`upl config agent=on`, then restart the server)")
        raise CliError("agent not loaded: restart the server so it installs (`upl server restart`), or check `upl logs --grep UplAgent`")
    payload = {"token": info["token"], "op": op, **{k: v for k, v in args.items() if v is not None}}
    try:
        with socket.create_connection(("127.0.0.1", info["port"]), timeout=timeout) as sock:
            sock.sendall((json.dumps(payload) + "\n").encode())
            data = b""
            while chunk := sock.recv(65536):
                data += chunk
    except OSError as e:
        raise CliError(f"agent on {cfg['name']} did not answer: {e}") from None
    reply = json.loads(data.decode("utf-8", "replace") or "{}")
    if not reply.get("ok"):
        raise CliError(f"agent: {reply.get('error', 'no reply')}")
    return reply["result"]


def recent(project: Project, cfg: dict, limit: int = 30) -> list[str]:
    """Agent events since the last call for this server, rendered compactly; empty when the agent is not available."""
    if is_unavailable(project, cfg):
        return []
    cursor = cfg.get("agent_cursor") or {}
    try:
        result = call(project, cfg, "events", timeout=5, since=cursor.get("next", 0), limit=200)
        if cursor.get("next") and cursor.get("epoch") != result["epoch"]:
            result = call(project, cfg, "events", timeout=5, since=0, limit=200)
    except CliError:
        return []
    fresh = server.load(project, cfg["name"])
    fresh["agent_cursor"] = {"epoch": result["epoch"], "next": result["next"]}
    server.save(project, fresh)
    cfg["agent_cursor"] = fresh["agent_cursor"]
    events = [e for e in result["events"] if e["type"] not in NOISY or e.get("cancelled") or e.get("block_use") or e.get("item_use")]
    lines = [l for e in events for l in render_event(e, server.packages(project))]
    if len(lines) > limit:
        lines = lines[:limit] + [f"… {len(lines) - limit} more lines (`upl agent events`)"]
    return lines


def is_unavailable(project: Project, cfg: dict) -> bool:
    return server.is_proxy(cfg) or not supported(cfg) or not enabled(project) or endpoint(project, cfg) is None


# ---------------------------------------------------------------- rendering


def _kv(data: dict, skip: tuple = ()) -> str:
    parts = []
    for key, value in data.items():
        if key in skip or value in (None, "", [], {}):
            continue
        if isinstance(value, dict):
            value = item_text(value) if "type" in value and "amount" in value else json.dumps(value, ensure_ascii=False)
        elif isinstance(value, list):
            value = ", ".join(str(v) for v in value)
        parts.append(f"{key}={value}" if not isinstance(value, bool) else (key if value else f"{key}=false"))
    return " ".join(parts)


def item_text(item: dict | None) -> str:
    if not item:
        return "empty"
    text = f"{item['type']}×{item['amount']}"
    if item.get("name"):
        text += f' "{item["name"]}"'
    extras = []
    if item.get("lore"):
        extras.append("lore: " + " / ".join(item["lore"])[:160])
    if item.get("enchants"):
        extras.append("ench " + ",".join(f"{k.split(':')[-1]}{v}" for k, v in item["enchants"].items()))
    if item.get("model") is not None:
        extras.append(f"model {item['model']}")
    if item.get("damage"):
        extras.append(f"damage {item['damage']}")
    if item.get("pdc"):
        extras.append("pdc " + ", ".join(f"{k}={v}" for k, v in item["pdc"].items())[:200])
    return text + (f" [{'; '.join(extras)}]" if extras else "")


def render_event(e: dict, packages: list[str]) -> list[str]:
    kind = e["type"]
    count = f" ×{e['n']}" if e.get("n", 1) > 1 else ""
    flag = " CANCELLED" if e.get("cancelled") is True else ""
    if kind == "exception":
        head = f"#{e['id']} EXCEPTION in {e.get('plugin') or '?'} ({e.get('where')}): {truncate(e.get('error', ''), 240)}{count}"
        context = _kv({k: e.get(k) for k in ("event", "listener", "command", "sender", "task")})
        lines = [head] + ([f"    {context}"] if context else [])
        return lines + logs.condense_trace(e.get("trace", []), packages)
    if kind in ("cancelled", "uncancelled"):
        return [f"#{e['id']} {e['event']} {kind} by {e['by']} ({e['listener']} @{e['priority']}){' for ' + e['subject'] if e.get('subject') else ''}{count}"]
    if kind == "slow-listener":
        return [f"#{e['id']} SLOW {e['ms']} ms: {e['by']} {e['listener']} on {e['event']} ({e.get('thread')}){count}"]
    if kind in ("gui-click", "gui-open", "gui-drag", "gui-close"):
        item = f" item {item_text(e['item'])}" if e.get("item") else ""
        rest = _kv(e, ("id", "t", "type", "n", "player", "item", "cancelled", "title"))
        return [f"#{e['id']} {kind} {e.get('player')} \"{e.get('title', '')}\" {rest}{item}{flag}{count}"]
    rest = _kv(e, ("id", "t", "type", "n", "cancelled"))
    return [f"#{e['id']} {kind} {rest}{flag}{count}"]


def render_player(p: dict) -> list[str]:
    out = [f"{p['name']} @ {p.get('at')} · {p.get('gamemode')}{' · op' if p.get('op') else ''} · hp {p.get('health')} · food {p.get('food')} "
           f"· lvl {p.get('level')} · ping {p.get('ping')}" + (f" · brand {p['brand']}" if p.get("brand") else "")]
    if p.get("effects"):
        out.append("effects: " + ", ".join(p["effects"]))
    if p.get("target_block") or p.get("target_entity"):
        target = p.get("target_entity")
        out.append("looking at: " + (p.get("target_block") or "") +
                   (f" · entity {target['type']} {target.get('name', '')}" if target else ""))
    if p.get("gui"):
        out += render_gui(p["gui"])
    if p.get("cursor"):
        out.append(f"cursor: {item_text(p['cursor'])}")
    held = p.get("held_slot")
    inv = p.get("inventory") or []
    out.append(f"inventory ({len(inv)} stacks, held slot {held}):" if inv else "inventory: empty")
    for it in inv:
        slot = it["slot"]
        where = {36: "boots", 37: "legs", 38: "chest", 39: "head", 40: "offhand"}.get(slot, f"hotbar {slot}" if slot < 9 else str(slot))
        out.append(f"  {where}: {item_text(it)}")
    board = p.get("scoreboard")
    if board and board.get("sidebar"):
        out.append(f"sidebar \"{board.get('sidebar_title', '')}\": " + " | ".join(board["sidebar"]))
    if p.get("permissions"):
        out.append(f"permissions ({len(p['permissions'])}): " + ", ".join(p["permissions"]))
    if p.get("pdc"):
        out.append("pdc: " + ", ".join(f"{k}={v}" for k, v in p["pdc"].items()))
    return out


def render_gui(g: dict) -> list[str]:
    if "slots" not in g:
        return [f"gui: {g.get('open', 'none')}"]
    out = [f'gui "{g.get("title", "")}" type={g.get("type")} size={g.get("size")} holder={g.get("holder") or "none"}']
    out += [f"  {it['slot']}: {item_text(it)}" for it in g.get("slots", [])]
    if g.get("cursor"):
        out.append(f"  cursor: {item_text(g['cursor'])}")
    return out


def render_entity(e: dict) -> str:
    extras = _kv(e, ("type", "name", "id", "at", "distance", "uuid"))
    distance = f"{e['distance']}m " if "distance" in e else ""
    return f"{distance}{e['type']} {e.get('name', '')} #{e.get('id')} @ {e.get('at')} {extras}".rstrip()


def render_block(b: dict) -> list[str]:
    out = [f"{b.get('type')} @ {b.get('at')} · {b.get('data')} · light {b.get('light')}"]
    if b.get("tile"):
        out.append(f"tile {b['tile']}" + (f" · name {b['custom_name']}" if b.get("custom_name") else ""))
    if b.get("lines"):
        out.append("sign: " + " | ".join(b["lines"]))
    for it in b.get("contents") or []:
        out.append(f"  {it['slot']}: {item_text(it)}")
    if b.get("pdc"):
        out.append("pdc: " + ", ".join(f"{k}={v}" for k, v in b["pdc"].items()))
    return out


def render_tree(value, indent: int = 0) -> list[str]:
    pad = "  " * indent
    if isinstance(value, dict):
        out = []
        for key, sub in value.items():
            if isinstance(sub, (dict, list)) and sub:
                out.append(f"{pad}{key}:")
                out += render_tree(sub, indent + 1)
            else:
                out.append(f"{pad}{key}: {sub}")
        return out
    if isinstance(value, list):
        out = []
        for sub in value:
            if isinstance(sub, (dict, list)):
                out.append(f"{pad}-")
                out += render_tree(sub, indent + 1)
            else:
                out.append(f"{pad}- {sub}")
        return out
    return [f"{pad}{value}"]


def render_status(s: dict) -> list[str]:
    out = [f"{s.get('server')} · TPS {', '.join(str(t) for t in s.get('tps', []))} · MSPT {s.get('mspt')} · heap {s.get('memory_mb')} MB · "
           f"up {s.get('uptime_s')}s · trace {'on' if s.get('trace') else 'off'}"]
    out.append("players: " + (", ".join(s.get("players") or []) or "none"))
    out += [f"world {w}" for w in s.get("worlds", [])]
    out.append("plugins: " + ", ".join(s.get("plugins", [])))
    if s.get("disabled"):
        out.append(f"DISABLED plugins (failed to enable?): {', '.join(s['disabled'])}")
    if s.get("tasks"):
        out.append("scheduled tasks: " + ", ".join(f"{k} {v}" for k, v in s["tasks"].items()))
    return out


# ---------------------------------------------------------------- CLI


def _target(project: Project) -> dict:
    cfg = server.load(project)
    if server.is_proxy(cfg):
        backends = [n for n in cfg.get("servers", []) if server.running(server.load(project, n))]
        if not backends:
            raise CliError("the agent runs on Paper/Folia servers, not on the proxy; pick a backend with -S NAME")
        cfg = server.load(project, backends[0])
    return cfg


def command(project: Project, a) -> list[str]:
    cfg = _target(project)
    action = a.action or "report"
    pk = server.packages(project)
    if action == "report":
        return report(project, cfg)
    if action == "status":
        return render_status(call(project, cfg, "status"))
    if action == "players":
        rows = call(project, cfg, "players")
        return [f"{p['name']} @ {p.get('at')} · {p.get('gamemode')}{' · op' if p.get('op') else ''}" +
                (f' · gui "{p["gui"]}"' if p.get("gui") else "") for p in rows] or ["no players online"]
    if action == "player":
        return render_player(call(project, cfg, "player", name=a.name))
    if action == "gui":
        return render_gui(call(project, cfg, "gui", name=a.name))
    if action == "look":
        result = call(project, cfg, "look", name=a.name)
        out = [f"{result['player']} eyes {result.get('eyes')}" + (f" · face {result['face']}" if result.get("face") else "")]
        out += render_block(result["block"]) if result.get("block") else ["no block within 6 blocks"]
        if result.get("entity"):
            out.append("entity: " + render_entity(result["entity"]))
        return out
    if action == "block":
        coords = dict(zip(("x", "y", "z"), a.coords)) if a.coords else {}
        return render_block(call(project, cfg, "block", name=a.player, world=a.world, **coords))
    if action == "entities":
        at = dict(zip(("x", "y", "z"), [float(v) for v in a.at.split(",")])) if a.at else {}
        rows = call(project, cfg, "entities", name=a.name, world=a.world, radius=a.radius, type=a.type, limit=a.limit, **at)
        return [render_entity(e) for e in rows] or ["no entities in range"]
    if action == "world":
        return render_tree(call(project, cfg, "world", world=a.world))
    if action == "plugins":
        rows = call(project, cfg, "plugins")
        return [f"{p['name']} {p['version']}{'' if p['enabled'] else ' DISABLED'}" +
                (f" · depends {', '.join(p['depend'])}" if p.get("depend") else "") for p in rows]
    if action == "plugin":
        return render_tree(call(project, cfg, "plugin", name=a.name))
    if action == "config":
        result = call(project, cfg, "config", plugin=a.plugin, path=a.path)
        value = result["value"]
        return [f"{result['plugin']} config{(' ' + result['path']) if result['path'] else ''} ({result['note']}):"] + \
            (value.rstrip().splitlines() if isinstance(value, str) else render_tree(value))
    if action == "files":
        result = call(project, cfg, "files", plugin=a.plugin, path=a.path)
        if "content" in result:
            return [f"{result['file']} ({result['size']} B):"] + result["content"].splitlines()
        return [f"{result['dir']}:"] + [f"  {f}" for f in result["files"]]
    if action == "inspect":
        result = call(project, cfg, "inspect", target=a.target, path=a.path, depth=a.depth, set=a.set)
        if "before" in result:
            return [f"{result['path']}: {result['before']} → {result['after']}"]
        return [f"{result['path']}:"] + render_tree(result["value"], 1)
    if action == "events":
        result = call(project, cfg, "events", since=a.since, limit=a.limit, types=a.type, grep=a.grep, player=a.player)
        lines = [l for e in result["events"] for l in render_event(e, pk)]
        return lines + [f"(next id {result['next']}; `--since {result['next']}` shows only newer events)"] if lines else \
            [f"no matching events (latest id {result['next']})"]
    if action == "wait":
        return _wait(project, cfg, a)
    if action == "perf":
        result = call(project, cfg, "perf", reset=a.reset or None, limit=a.limit)
        out = [f"TPS {', '.join(str(t) for t in result.get('tps', []))} · MSPT {result.get('mspt')} · trace {'on' if result['trace'] else 'off'}"]
        for row in result["listeners"]:
            out.append(f"{row['total_ms']:>9} ms total · {row['calls']:>7} calls · avg {row['avg_us']} µs · max {row['max_ms']} ms · "
                       f"{row['plugin']} {row['listener'].rsplit('.', 1)[-1]} on {row['event']}" +
                       (f" · cancelled {row['cancels']}×" if row["cancels"] else ""))
        return out if result["listeners"] else out + ["no listener timings yet (trace is off or nothing ran)"]
    if action == "threads":
        result = call(project, cfg, "threads", filter=a.filter, frames=a.frames)
        out = [f"deadlocked threads: {result['deadlocked']}"]
        for t in result["threads"]:
            out.append(f"{t['name']} [{t['state']}]" + (f" waiting on {t['waiting_on']}" if t.get("waiting_on") else "") +
                       (" DEADLOCKED" if t.get("deadlocked") else ""))
            out += logs.condense_trace([f"at {f}" for f in t["frames"]], pk)
        return out
    if action == "trace":
        on = {"on": True, "off": False}.get(a.state) if a.state else None
        result = call(project, cfg, "trace", on=on, slow_ms=a.slow_ms)
        return [f"listener tracing {'on' if result['trace'] else 'off'} · slow threshold {result['slow_ms']} ms"]
    if action == "sudo":
        text = " ".join(a.text)
        call(project, cfg, "sudo", name=a.name, text=text)
        return [f"{a.name} > {text}"] + _settle(project, a.wait)
    if action == "click":
        result = call(project, cfg, "click", name=a.name, slot=a.slot, click=a.click, key=a.key)
        return [f"simulated {result['click']} click on slot {result['slot']} ({item_text(result.get('item'))}): "
                f"{'CANCELLED' if result['cancelled'] else 'not cancelled'} · gui now \"{result['gui_after']}\"",
                f"note: {result['note']}"] + _settle(project, a.wait)
    if action == "interact":
        result = call(project, cfg, "interact", name=a.name, action="left" if a.left else "right", air=a.air or None,
                      hand="off" if a.offhand else None)
        return [f"simulated {result['action']} · block {result.get('block', 'none')} · item {item_text(result.get('item'))} · "
                f"block use {result['block_use']} · item use {result['item_use']}", f"note: {result['note']}"] + _settle(project, a.wait)
    if action == "perm":
        result = call(project, cfg, "perm", name=a.name, permission=a.permission, value=a.value)
        return [f"{result['player']}: {result['permission']} set {result['set']} → hasPermission {result['has_now']}", f"note: {result['note']}"]
    raise CliError(f"unknown agent action {action}")


def _wait(project: Project, cfg: dict, a) -> list[str]:
    result = call(project, cfg, "wait", timeout=a.timeout + 10, since=a.since, types=a.type, grep=a.grep, player=a.player,
                  timeout_ms=int(a.timeout * 1000))
    if result.get("timeout"):
        raise CliError(f"no matching agent event within {a.timeout:g}s (latest id {result['next']})")
    return render_event(result["event"], server.packages(project)) + [f"(next id {result['next']})"]


def _settle(project: Project, wait: float) -> list[str]:
    import time

    time.sleep(wait)
    return server.activity(project)


def report(project: Project, cfg: dict) -> list[str]:
    """One-shot overview of what is wrong: health, disabled plugins, exceptions, cancels, slow listeners, deadlocks."""
    pk = server.packages(project)
    status = call(project, cfg, "status")
    out = render_status(status)
    events = call(project, cfg, "events", since=0, limit=300, types=["exception", "cancelled", "slow-listener", "kick", "login"])
    by_kind: dict[str, list[dict]] = {}
    for e in events["events"]:
        by_kind.setdefault(e["type"], []).append(e)
    exceptions = by_kind.get("exception", [])
    if exceptions:
        groups: dict[tuple, list[dict]] = {}
        for e in exceptions:
            groups.setdefault((e.get("plugin"), e.get("error", "").split(":")[0], e.get("where")), []).append(e)
        out.append(f"exceptions ({len(exceptions)} records, {len(groups)} distinct):")
        for items in groups.values():
            last = items[-1]
            lines = render_event(last, pk)
            lines[0] += f" (seen {sum(i.get('n', 1) for i in items)}×)" if len(items) > 1 else ""
            out += lines
    else:
        out.append("exceptions: none recorded")
    for kind, title in (("cancelled", "cancelled events"), ("slow-listener", "slow listeners"), ("kick", "kicks"), ("login", "refused logins")):
        if by_kind.get(kind):
            out.append(f"{title} (last {min(8, len(by_kind[kind]))} of {len(by_kind[kind])}):")
            out += [l for e in by_kind[kind][-8:] for l in render_event(e, pk)]
    perf = call(project, cfg, "perf", limit=5)
    heavy = [r for r in perf["listeners"] if r["max_ms"] >= 5 or r["total_ms"] >= 50]
    if heavy:
        out.append("heaviest listeners:")
        out += [f"  {r['plugin']} {r['listener'].rsplit('.', 1)[-1]} on {r['event']}: {r['calls']} calls, {r['total_ms']} ms total, max {r['max_ms']} ms"
                for r in heavy]
    threads = call(project, cfg, "threads", frames=12)
    if threads["deadlocked"]:
        out.append(f"DEADLOCK: {threads['deadlocked']} threads (`upl agent threads` for stacks)")
    main = next((t for t in threads["threads"] if t["name"].lower() == "server thread"), None)
    if main and main["state"] == "blocked":
        out.append(f"main thread is {main['state']} on {main['waiting_on']} (`upl agent threads`)")
    out.append(f"(events up to #{events['next']}; `upl agent events --type exception` for full traces)")
    return out
