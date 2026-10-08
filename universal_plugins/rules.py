from __future__ import annotations

import re
from dataclasses import dataclass, field

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


@dataclass(frozen=True)
class Rule:
    id: str
    severity: str
    pattern: re.Pattern
    message: str
    raw: bool = False
    langs: tuple[str, ...] = ("java", "kt")
    unless_file: re.Pattern | None = None
    when: str | None = None


def _r(pattern: str, flags: int = 0) -> re.Pattern:
    return re.compile(pattern, flags)


RULES = (
    Rule("SEC-SQL-CONCAT", "medium",
         _r(r"\"\s*(?:SELECT|INSERT|UPDATE|DELETE|REPLACE|UPSERT|MERGE)\b[^\"]*\"\s*\+\s*[\w(]|\"\s*(?:SELECT|INSERT|UPDATE|DELETE|REPLACE)\b[^\"]*\$\{?[a-z]", re.I),
         "SQL text built by concatenation/templating; use PreparedStatement parameters for any value that is not a trusted constant", raw=True),
    Rule("SEC-CMD-INJECT", "medium", _r(r"dispatchCommand\s*\([^;]*?(?:\"\s*\+|\+\s*\w|\$\{?\w)"),
         "console command assembled from variables; validate/escape player-controlled parts (names, args, chat)", raw=True),
    Rule("SEC-MINIMESSAGE-INJECT", "medium", _r(r"(?:deserialize|parse)\s*\([^;]*?(?:\"\s*\+|\+\s*\w|\$\{?\w)"),
         "MiniMessage input concatenated with variables lets players inject tags (click/run_command); pass user text via Placeholder.unparsed/TagResolver", raw=True, when="minimessage"),
    Rule("SEC-PROCESS-EXEC", "high", _r(r"Runtime\.getRuntime\(\)\.exec\s*\(|\bProcessBuilder\s*\("),
         "spawns OS processes; never pass player/config input, prefer removing"),
    Rule("SEC-DESERIALIZATION", "medium", _r(r"\b(?:Bukkit)?ObjectInputStream\s*\("),
         "Java deserialization; only read data the plugin wrote itself, never network/player-supplied bytes"),
    Rule("SEC-SCRIPT-EVAL", "medium", _r(r"\bScriptEngineManager\b|\bGroovyShell\b|\bnew\s+Interpreter\s*\("),
         "dynamic script evaluation; ensure scripts never contain player input"),
    Rule("SEC-HARDCODED-SECRET", "high",
         _r(r"(?i)\b\w*(?:password|passwd|secret|token|api_?key)\w*\s*[:=]\s*\"[^\"$\s]{6,}\""),
         "credential-like literal in source; load from config/env and keep it out of VCS", raw=True),
    Rule("SEC-PLAIN-HTTP", "low", _r(r"\"http://(?!localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])"),
         "plain HTTP endpoint; use HTTPS", raw=True),
    Rule("SEC-TRUST-ALL", "high", _r(r"\bX509TrustManager\b|setHostnameVerifier\s*\(\s*\(?[^)]*\)?\s*->\s*true|ALLOW_ALL_HOSTNAME"),
         "custom TLS trust/hostname verification; make sure certificates are actually validated"),
    Rule("SEC-SET-OP", "medium", _r(r"\.setOp\s*\(\s*true|\.isOp\s*=\s*true"),
         "grants operator programmatically; gate behind explicit permission checks"),
    Rule("SEC-PATH-TRAVERSAL", "medium",
         _r(r"(?:new\s+File|Paths?\.(?:get|of)|\.resolve)\s*\([^;]*(?:args\[|\.getName\(\)|getDisplayName|getMessage\(\))"),
         "file path built from command args/names; normalize and reject '..' and separators"),
    Rule("CONC-THREAD-SLEEP", "medium", _r(r"\bThread\.sleep\s*\("),
         "Thread.sleep freezes the server tick if this runs on the main/region thread; use the scheduler"),
    Rule("CONC-BLOCKING-WAIT", "medium", _r(r"\.join\s*\(\s*\)|\b\w*(?:[Ff]uture|[Tt]ask)\w*\s*\.get\s*\(\s*\)"),
         "blocking wait on a future/thread; stalls the tick when called from game threads"),
    Rule("CONC-UNMANAGED-THREAD", "low", _r(r"\bnew\s+Thread\s*\(|\bExecutors\.new\w+\s*\("),
         "thread/executor created without shutdown in this file; stop it in onDisable to avoid leaks on reload",
         unless_file=_r(r"\.shutdown(?:Now)?\s*\(|\.interrupt\s*\(")),
    Rule("FOLIA-BUKKIT-SCHEDULER", "high",
         _r(r"\b(?:Bukkit|getServer\(\)|server)\.getScheduler\s*\(\)|\bBukkitRunnable\b|\bBukkitScheduler\b"),
         "descriptor declares folia-supported but BukkitScheduler is unsupported on Folia; use Global/Region/Entity/Async schedulers",
         when="folia"),
    Rule("LEAK-ENTITY-REFERENCE", "medium",
         _r(r"\b(?:private|protected|public|static|internal)\b[^=(]*\b(?:Map|HashMap|LinkedHashMap|ConcurrentHashMap|Set|HashSet|List|ArrayList|Collection|Cache|MutableMap|MutableSet|MutableList|Deque|Queue)\s*<[^=;]*\b(?:Player|Entity|LivingEntity|HumanEntity|World|Chunk)\b\s*[,>]"),
         "long-lived collection holds Player/Entity/World objects; keep UUIDs/keys instead to avoid memory leaks after quit/unload"),
    Rule("API-OFFLINE-PLAYER-BY-NAME", "medium", _r(r"getOfflinePlayer\s*\(\s*(?:\"|args\[|\w*[Nn]ame\b)"),
         "getOfflinePlayer(String) may do a blocking Mojang lookup; use getOfflinePlayerIfCached/UUIDs or run async", raw=True),
    Rule("API-SERVER-INTERNALS", "low", _r(r"^\s*import\s+(?:net\.minecraft\.|org\.bukkit\.craftbukkit\.)"),
         "uses server internals (NMS/CraftBukkit); breaks across Minecraft updates, isolate behind an adapter"),
    Rule("ERR-EMPTY-CATCH", "low", _r(r"catch\s*\([^)]*\)\s*\{\s*\}"), "exception swallowed silently; at least log it"),
    Rule("ERR-PRINT-STACKTRACE", "low", _r(r"\.printStackTrace\s*\(\s*\)"), "printStackTrace bypasses the plugin logger; use getLogger()/SLF4J with the exception"),
    Rule("ERR-STDOUT", "low", _r(r"\bSystem\.(?:out|err)\.print"), "System.out/err in plugin code; use the plugin logger"),
)

ASYNC_START = _r(
    r"run\w*Asynchronously\s*\(|getAsyncScheduler\s*\(\)|CompletableFuture\.(?:runAsync|supplyAsync)\s*\("
    r"|\.then(?:Accept|Apply|Run|Compose)(?:Async)?\s*\(|\.whenComplete(?:Async)?\s*\("
    r"|\(\s*(?:final\s+)?(?:@\w+\s+)?(?:\w+\.)*Async\w*Event\s+\w+\s*\)|\w+\s*:\s*(?:\w+\.)*Async\w*Event\s*\)"
)
SYNC_HOP = _r(r"\brunTask(?:Later|Timer)?\s*\(|callSyncMethod\s*\(|getGlobalRegionScheduler\s*\(\)|getRegionScheduler\s*\(\)|\.getScheduler\(\)\s*\.\s*(?:run|execute)\s*\(")
MAIN_THREAD_ONLY = _r(
    r"\.(?:setType|setBlockData|breakNaturally|teleport|spawnEntity|spawn|dropItem|dropItemNaturally|setHealth|damage"
    r"|addPotionEffect|removePotionEffect|setGameMode|openInventory|closeInventory|setVelocity|setFireTicks|getNearbyEntities"
    r"|getChunkAt|loadChunk|createExplosion|strikeLightning|addPassenger|kickPlayer|setOp|giveExp|setLevel|callEvent"
    r"|dispatchCommand|setItemInMainHand|setStorageContents|setContents)\s*\("
)


@dataclass
class SourceFile:
    rel: str
    lang: str
    text: str
    code_lines: list[str] = field(default_factory=list)
    raw_lines: list[str] = field(default_factory=list)


def preprocess(rel: str, text: str) -> SourceFile:
    lang = "kt" if rel.endswith((".kt", ".kts")) else "java"
    no_comments, no_strings = _blank(text)
    return SourceFile(rel, lang, text, no_strings.split("\n"), no_comments.split("\n"))


def _blank(text: str) -> tuple[str, str]:
    keep, code = [], []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        two = text[i:i + 2]
        if two == "//":
            j = text.find("\n", i)
            j = n if j == -1 else j
            pad = " " * (j - i)
            keep.append(pad)
            code.append(pad)
            i = j
        elif two == "/*":
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            pad = re.sub(r"[^\n]", " ", text[i:j])
            keep.append(pad)
            code.append(pad)
            i = j
        elif text.startswith('"""', i):
            j = text.find('"""', i + 3)
            j = n if j == -1 else j + 3
            keep.append(text[i:j])
            code.append('"' + re.sub(r"[^\n]", " ", text[i + 1:j - 1]) + '"')
            i = j
        elif ch in "\"'":
            j = i + 1
            while j < n and text[j] != ch and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            j = min(j + 1, n)
            keep.append(text[i:j])
            code.append(ch + " " * max(0, j - i - 2) + (ch if j - i >= 2 else ""))
            i = j
        else:
            keep.append(ch)
            code.append(ch)
            i += 1
    return "".join(keep), "".join(code)


def _suppressed(lines: list[str], index: int, rule_id: str) -> bool:
    for k in (index, index - 1):
        if 0 <= k < len(lines) and "universal-plugins:ignore" in lines[k]:
            tail = lines[k].split("universal-plugins:ignore", 1)[1]
            ids = re.findall(r"[A-Z]+(?:-[A-Z]+)+", tail)
            if not ids or rule_id in ids:
                return True
    return False


def check_file(src: SourceFile, context: set[str]) -> list[dict]:
    findings = []
    original = src.text.split("\n")
    for rule in RULES:
        if src.lang not in rule.langs or (rule.when and rule.when not in context):
            continue
        if rule.unless_file and rule.unless_file.search(src.text):
            continue
        lines = src.raw_lines if rule.raw else src.code_lines
        if rule.id == "ERR-EMPTY-CATCH":
            joined = "\n".join(lines)
            for m in rule.pattern.finditer(joined):
                line_no = joined.count("\n", 0, m.start())
                if not _suppressed(original, line_no, rule.id):
                    findings.append(_finding(rule.id, rule.severity, src.rel, line_no, rule.message, original))
            continue
        for idx, line in enumerate(lines):
            if rule.pattern.search(line) and not _suppressed(original, idx, rule.id):
                findings.append(_finding(rule.id, rule.severity, src.rel, idx, rule.message, original))
    findings.extend(_async_misuse(src, original))
    return findings


def _async_misuse(src: SourceFile, original: list[str]) -> list[dict]:
    findings, regions, depth = [], [], 0
    for idx, line in enumerate(src.code_lines):
        start = ASYNC_START.search(line)
        hop = SYNC_HOP.search(line)
        opened = start or hop
        current = next((r["kind"] for r in reversed(regions) if r["open"] is not None), None)
        if opened:
            kind = "async" if start and (not hop or start.start() >= hop.start()) else "sync"
            regions.append({"kind": kind, "open": None, "born": idx})
            segment, effective = line[opened.end():], kind
        else:
            segment, effective = line, current
        if effective == "async":
            call = MAIN_THREAD_ONLY.search(segment)
            if call and not _suppressed(original, idx, "CONC-ASYNC-BUKKIT-API"):
                findings.append(_finding(
                    "CONC-ASYNC-BUKKIT-API", "medium", src.rel, idx,
                    f"`{call.group().strip('.( ')}` appears to run off the main thread; hop back with the (region) scheduler", original))
        for ch in line:
            if ch == "{":
                pending = next((r for r in reversed(regions) if r["open"] is None), None)
                if pending:
                    pending["open"] = depth
                depth += 1
            elif ch == "}":
                depth -= 1
                regions = [r for r in regions if r["open"] is None or r["open"] < depth]
        regions = [r for r in regions if r["open"] is not None or idx - r["born"] < 3]
    return findings


def _finding(rule_id, severity, rel, idx, message, original) -> dict:
    snippet = original[idx].strip() if idx < len(original) else ""
    return {"rule": rule_id, "severity": severity, "file": rel, "line": idx + 1, "message": message, "snippet": snippet[:140]}
