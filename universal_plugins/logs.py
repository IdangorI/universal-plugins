from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from universal_plugins.util import strip_colors, truncate

LATEST = re.compile(r"^\[(\d\d:\d\d:\d\d)\] \[([^\]]*?)/(\w+)\](?: \[[\w.$]+\])?: ?(.*)$")
CONSOLE = re.compile(r"^\[(\d\d:\d\d:\d\d) (\w+)\]: ?(.*)$")
NOISE = re.compile(
    r"^Thread RCON Client /[\d.:]+ (?:started|shutting down)$|^\[Rcon\]|^\*{10,}$|SERVER IS RUNNING IN OFFLINE/INSECURE MODE"
    r"|^The server will make no attempt to authenticate|^While this makes the game possible to play without internet"
    r"|^To change this, set \"online-mode\"|^It is recommended that you update as soon as possible|^https://papermc\.io/downloads"
    r"|^Whilst this makes it possible to use BungeeCord|^Please see http://www\.spigotmc\.org/wiki/firewall-guide"
    r"|^The proxy is running in offline mode"
)
CONTINUATION = re.compile(r"^\s+at |^\s*Caused by: |^\s*\.\.\. \d+ more")
EXCEPTION_HEADER = re.compile(r"^[\w.$]+(?:Exception|Error|Throwable)\b")
RAW_PROBLEM = re.compile(r"Exception|Error|FAILED|Caused by|^\s+at ")
LEVELS = {"TRACE": 0, "DEBUG": 0, "INFO": 1, "WARN": 2, "WARNING": 2, "ERROR": 3, "FATAL": 3, "RAW": 1}
JAR_SUFFIX = re.compile(r"\s*~?\[[^\]]*\]\s*$")

DIAGNOSES = (
    (r"UnsupportedClassVersionError.*?class file version (\d+)", lambda m: f"class compiled for Java {int(float(m.group(1))) - 44}, but the JVM is older; lower the toolchain/release or run a newer Java"),
    (r"You need to agree to the EULA", lambda m: "EULA not accepted; run `upl server setup --accept-eula` after the user agrees to https://aka.ms/MinecraftEULA"),
    (r"FAILED TO BIND TO PORT", lambda m: "server port in use; change it with `upl server props server-port=<port>` or stop the other process"),
    (r"Could not load '([^']+)'", lambda m: f"plugin jar {Path(m.group(1)).name} failed to load; see the cause below it"),
    (r"(?:Unknown|missing) dependenc(?:y|ies)[^\[]*\[([^\]]+)\]", lambda m: f"missing plugin dependencies [{m.group(1)}]; install with `upl server addplugin <slug>`"),
    (r"InvalidDescriptionException|InvalidPluginException: .*(?:descriptor|plugin\.yml)", lambda m: "plugin descriptor is invalid (plugin.yml / paper-plugin.yml)"),
    (r"Ambiguous plugin name `?([^`'\s]+)", lambda m: f"two jars provide plugin {m.group(1)}; remove the stale one from plugins/"),
    (r"(?:NoClassDefFoundError|ClassNotFoundException): ([\w.$/]+)", lambda m: f"{m.group(1).replace('/', '.')} missing at runtime; shade+relocate it, add it to `libraries`, or declare the providing plugin in depend"),
    (r"(NoSuchMethodError|NoSuchFieldError|AbstractMethodError|IncompatibleClassChangeError): (.+)", lambda m: f"{m.group(1)}: binary mismatch between the API compiled against and the server/dependency at runtime ({truncate(m.group(2), 90)})"),
    (r"Asynchronous [\w ]+!|Thread failed main thread check|Accessing .* off-?main|IllegalStateException: Async|not on the main thread|Cannot .* asynchronously|may only be triggered synchronously",lambda m: "Bukkit API used off the main thread (AsyncCatcher); hop back with the scheduler (Folia: region/entity scheduler)"),
    (r"Error occurred while enabling (\S+)", lambda m: f"{m.group(1)} threw in onEnable and was disabled"),
    (r"Could not pass event (\w+) to (\S+)", lambda m: f"listener for {m.group(1)} in {m.group(2)} threw"),
    (r"Unhandled exception executing (?:command )?'([^']+)' in plugin (\S+)", lambda m: f"command '{m.group(1)}' of {m.group(2)} threw"),
    (r"(?:Task #\d+ for|Plugin) (\S+(?: v\S+)?) generated an exception", lambda m: f"scheduled task of {m.group(1)} threw"),
    (r"Can't keep up! Is the server overloaded\? Running (\d+)ms", lambda m: f"tick lag ({m.group(1)}ms behind); profile with `upl cmd \"spark profiler start --timeout 30\"` or check `mspt`"),
    (r"The server has stopped responding|Server has not responded for|Watchdog", lambda m: "main thread hang (watchdog); look for plugin frames in the thread dump"),
    (r"Nag author\(s\): '([^']*)' of '([^']+)' about the following: (.+)", lambda m: f"{m.group(2)} nag: {truncate(m.group(3), 120)}"),
    (r"Legacy plugin (\S+)", lambda m: f"{m.group(1)} has no api-version and runs in legacy mode"),
    (r"has failed to register events for (?:class )?(\S+) because (\S+) does not exist", lambda m: f"{m.group(1)} handles {m.group(2)}, which does not exist on this server version"),
    (r"zip END header not found|ZipException|error in opening zip file", lambda m: "corrupt plugin jar (redeploy it)"),
    (r"OutOfMemoryError", lambda m: "out of memory; raise memory in .universal-plugins/server.json or look for leaks"),
    (r"ConcurrentModificationException", lambda m: "collection modified during iteration or from another thread"),
)
DIAGNOSES = tuple((re.compile(p), f) for p, f in DIAGNOSES)


@dataclass
class Entry:
    time: str
    thread: str
    level: str
    message: str
    extra: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join([self.message, *self.extra])


def parse(text: str) -> list[Entry]:
    entries: list[Entry] = []
    for raw in strip_colors(text).splitlines():
        line = raw.rstrip()
        if not line:
            continue
        entry = None
        if match := LATEST.match(line):
            entry = Entry(match.group(1), match.group(2), match.group(3).upper(), match.group(4))
        elif match := CONSOLE.match(line):
            entry = Entry(match.group(1), "", match.group(2).upper(), match.group(3))
        if entry and entries and CONTINUATION.match(entry.message) and entries[-1].thread == entry.thread:
            entries[-1].extra.append(entry.message)
        elif entry:
            entries.append(entry)
        elif entries and (line[:1].isspace() or line.startswith(("Caused by", "...")) or entries[-1].extra
                          or (LEVELS.get(entries[-1].level, 1) >= 2 and EXCEPTION_HEADER.match(line))):
            entries[-1].extra.append(line)
        else:
            entries.append(Entry("", "", "ERROR" if RAW_PROBLEM.search(line) else "RAW", line))
    return [e for e in entries if not NOISE.search(e.message)]


def read_from(path: Path, offset: int) -> tuple[str, int]:
    try:
        size = path.stat().st_size
    except OSError:
        return "", 0
    if size < offset:
        offset = 0
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    cut = data.rfind(b"\n") + 1
    return data[:cut].decode("utf-8", "replace"), offset + cut


def condense_trace(extra: list[str], packages: list[str]) -> list[str]:
    out, skipped, kept_in_block = [], 0, 0
    budget = 2 if packages else 5

    def flush():
        nonlocal skipped
        if skipped:
            out.append(f"      … {skipped} frames")
            skipped = 0

    for line in extra:
        stripped = line.strip()
        if stripped.startswith("at "):
            frame = JAR_SUFFIX.sub("", stripped[3:])
            frame = re.sub(r"^[\w.-]+(?:@[\w.-]+)?//", "", frame)
            own = any(frame.startswith(p + ".") for p in packages)
            if own or kept_in_block < budget:
                flush()
                out.append(f"    {'>' if own else ' '} at {frame}")
                kept_in_block += 1
            else:
                skipped += 1
        elif re.match(r"^\.\.\. \d+ more$", stripped):
            skipped += int(stripped.split()[1])
        else:
            flush()
            out.append(f"    {truncate(stripped, 240)}")
            kept_in_block = 0
    flush()
    return out


def summarize(entries: list[Entry], packages: list[str], min_level: str = "INFO", grep: str | None = None,
              plugin: str | None = None, limit: int = 120) -> list[str]:
    threshold = LEVELS.get(min_level.upper(), 1)
    pattern = re.compile(grep, re.I) if grep else None
    groups: OrderedDict[tuple, list[Entry]] = OrderedDict()
    for e in entries:
        if LEVELS.get(e.level, 1) < threshold and not (threshold <= 2 and any(x.lstrip().startswith("at ") for x in e.extra)):
            continue
        if pattern and not pattern.search(e.text):
            continue
        if plugin and f"[{plugin}]" not in e.message and plugin.lower() not in e.text.lower():
            continue
        key = (e.level, re.sub(r"\d+", "#", e.message), next((x.strip() for x in e.extra if not x.strip().startswith("at ")), ""))
        groups.setdefault(key, []).append(e)
    out = []
    for items in groups.values():
        first = items[0]
        thread = f" {first.thread}" if first.thread and first.thread != "Server thread" else ""
        count = f" (×{len(items)}, last {items[-1].time})" if len(items) > 1 else ""
        out.append(f"[{first.time} {first.level}{thread}] {truncate(first.message, 300)}{count}")
        if first.extra:
            out.extend(condense_trace(first.extra, packages))
    if len(out) > limit:
        hidden = len(out) - limit
        out = out[:limit // 3] + [f"… {hidden} lines omitted (narrow with --grep/--level/--plugin) …"] + out[-(limit - limit // 3):]
    return out


def diagnose(entries: list[Entry]) -> list[str]:
    hints = OrderedDict()
    for e in entries:
        if LEVELS.get(e.level, 1) < 2 and "Exception" not in e.text and "Error" not in e.text:
            continue
        text = e.text
        for pattern, explain in DIAGNOSES:
            match = pattern.search(text)
            if match:
                hints.setdefault(explain(match), None)
    return list(hints)


def enabled_plugins(entries: list[Entry]) -> list[str]:
    names = []
    for e in entries:
        match = re.search(r"Enabling (\S+) v(\S+)", e.message) or re.search(r"Loaded plugin (\S+) (\S+)", e.message)
        if match:
            names.append(f"{match.group(1)} {match.group(2)}")
    return list(dict.fromkeys(names))
