from __future__ import annotations

import fnmatch
import json
import re
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

from universal_plugins import __version__, rules, yamlish
from universal_plugins.project import DESCRIPTOR_NAMES, Project, pending_changes
from universal_plugins.util import mc_version_of, read_text, stamp, write_json

SERVER_APIS = {"paper-api", "spigot-api", "bukkit", "spigot", "paper-server", "folia-api", "velocity-api", "bungeecord-api", "purpur-api"}
COMPILE_CONFIGS = {"implementation", "api", "shadow", "compile", "runtimeOnly"}
GRADLE_CONFIGS = (
    "implementation|api|compileOnly|compileOnlyApi|runtimeOnly|shadow|library|paperLibrary|testImplementation"
    "|testCompileOnly|annotationProcessor|kapt|ksp"
)
GRADLE_DEP = re.compile(rf"\b({GRADLE_CONFIGS})\s*\(?\s*[\"']([^\"':\s]+):([^\"':\s]+)(?::([^\"'\s]+))?[\"']")
GRADLE_CATALOG_DEP = re.compile(rf"\b({GRADLE_CONFIGS})\s*\(?\s*libs\.([\w.]+?)(?:\.get\(\))?\s*\)?\s*$", re.M)
DEV_BUNDLE = re.compile(r"\b(?:paperweight\.)?(paper|folia)DevBundle\s*\(\s*[\"']([^\"']+)")
GRADLE_PLUGIN = re.compile(r"\bid\s*\(?\s*[\"']([\w.-]+)[\"']\s*\)?(?:\s+version\s*\(?\s*[\"']([^\"']+)[\"'])?")
KOTLIN_PLUGIN = re.compile(r"\bkotlin\s*\(\s*\"([\w.-]+)\"\s*\)(?:\s+version\s+\"([^\"]+)\")?")
CATALOG_PLUGIN = re.compile(r"\balias\s*\(\s*libs\.plugins\.([\w.]+)\s*\)")
GRADLE_REPO = re.compile(r"(?:maven\s*\(\s*(?:url\s*=\s*)?|url\s*=?\s*)(?:uri\s*\()?\s*[\"'](https?://[^\"']+)")
JAVA_VERSION = (
    re.compile(r"JavaLanguageVersion\.of\s*\(\s*(\d+)"),
    re.compile(r"jvmToolchain\s*\(\s*(\d+)"),
    re.compile(r"options\.release\.set\s*\(\s*(\d+)"),
    re.compile(r"\brelease\s*=\s*(\d+)"),
    re.compile(r"JavaVersion\.VERSION_(?:1_)?(\d+)"),
)
VAR_REF = re.compile(r"\$\{?(?:project\.|property\(\")?([\w.]+?)(?:\"\))?\}?(?=$|[^\w.])")
PACKAGE = re.compile(r"^\s*package\s+([\w.]+)", re.M)
TYPE_DECL = re.compile(r"^[ \t]*(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:public|private|protected|internal|abstract|final|sealed|open|data|static|inner|annotation|value|enum)\s+)*(class|interface|enum|record|object)\s+(\w+)([^{\n]*)", re.M)
IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+)", re.M)
HANDLER_JAVA = re.compile(r"@(EventHandler|Subscribe)\b(?:\([^)]*\))?\s+(?:@\w+\s+)*(?:(?:public|private|protected|final|synchronized)\s+)*(?:void|EventTask|\w+)\s+\w+\s*\(\s*(?:final\s+)?(?:@\w+\s+)?([\w.]+)")
HANDLER_KT = re.compile(r"@(EventHandler|Subscribe)\b(?:\([^)]*\))?\s+(?:@\w+\s+)*(?:(?:public|private|internal|override)\s+)*fun\s+\w+\s*\(\s*\w+\s*:\s*([\w.]+)")
GET_COMMAND = re.compile(r"getCommand\s*\(\s*\"([^\"]+)\"")
PERMISSION = re.compile(r"(?:hasPermission|permission|requiresPermission|withPermission)\s*\(\s*\"([^\"]+)\"")
COMMAND_MARKERS = re.compile(r"\b(?:CommandExecutor|TabExecutor|TabCompleter|BasicCommand|SimpleCommand|RawCommand|BrigadierCommand|BukkitCommand)\b|Commands\.literal\s*\(|LiteralArgumentBuilder|@CommandAlias|@Command\s*\(|CommandAPICommand|LifecycleEvents\.COMMANDS")
INTEGRATIONS = {
    "net.milkbowl.vault": "Vault", "me.clip.placeholderapi": "PlaceholderAPI", "net.luckperms": "LuckPerms",
    "com.comphenix.protocol": "ProtocolLib", "com.github.retrooper.packetevents": "PacketEvents", "io.github.retrooper.packetevents": "PacketEvents",
    "com.sk89q.worldguard": "WorldGuard", "com.sk89q.worldedit": "WorldEdit", "com.fastasyncworldedit": "FAWE",
    "net.kyori.adventure.text.minimessage": "MiniMessage", "net.kyori.adventure": "Adventure",
    "io.papermc.paper.command.brigadier": "Paper Brigadier commands", "io.papermc.paper.plugin.lifecycle": "Paper lifecycle API",
    "io.papermc.paper.threadedregions": "Folia region schedulers", "io.papermc.paper.registry": "Paper registry API",
    "com.mojang.brigadier": "Brigadier", "dev.jorel.commandapi": "CommandAPI", "co.aikar.commands": "ACF", "org.incendo.cloud": "Cloud",
    "dev.rollczi.litecommands": "LiteCommands", "revxrsal.commands": "Lamp", "com.zaxxer.hikari": "HikariCP", "redis.clients.jedis": "Jedis",
    "io.lettuce": "Lettuce", "com.mongodb": "MongoDB", "org.bstats": "bStats", "net.citizensnpcs": "Citizens", "io.lumine.mythic": "MythicMobs",
    "com.google.inject": "Guice", "dagger": "Dagger", "org.spongepowered.configurate": "Configurate", "de.exlll.configlib": "ConfigLib",
    "dev.dejvokep.boostedyaml": "BoostedYAML", "org.jetbrains.exposed": "Exposed", "org.hibernate": "Hibernate", "org.jooq": "jOOQ",
    "com.github.benmanes.caffeine": "Caffeine", "net.minecraft": "NMS", "org.bukkit.craftbukkit": "CraftBukkit internals",
    "com.velocitypowered": "Velocity API", "net.md_5.bungee": "BungeeCord API", "kotlinx.coroutines": "Kotlin coroutines",
    "com.github.shynixn.mccoroutine": "MCCoroutine", "org.geysermc.floodgate": "Floodgate", "com.github.stefvanschie.inventoryframework": "InventoryFramework",
    "dev.triumphteam.gui": "Triumph GUI", "xyz.xenondevs.invui": "InvUI",
}
STORAGE = (
    (re.compile(r"jdbc:(\w+)"), None), (re.compile(r"\bHikari(?:Config|DataSource)\b"), "HikariCP"),
    (re.compile(r"getPersistentDataContainer\s*\(|PersistentDataType\."), "PersistentDataContainer"),
    (re.compile(r"\bYamlConfiguration\b|getConfig\s*\(\)"), "YAML config"), (re.compile(r"\bMongoClient"), "MongoDB"),
    (re.compile(r"\bJedis(?:Pool)?\b|RedisClient"), "Redis"), (re.compile(r"\bGson\b|ObjectMapper"), "JSON files"),
)
SCHEDULING = (
    ("bukkit-sync", re.compile(r"\brunTask(?:Later|Timer)?\s*\(|callSyncMethod")),
    ("bukkit-async", re.compile(r"run\w*Asynchronously\s*\(")),
    ("folia-schedulers", re.compile(r"get(?:Global)?RegionScheduler\s*\(\)|getAsyncScheduler\s*\(\)|\.getScheduler\(\)\s*\.\s*(?:run|execute|runDelayed|runAtFixedRate)\s*\(")),
    ("completable-futures", re.compile(r"CompletableFuture\.")),
    ("executors", re.compile(r"Executors\.new")),
    ("coroutines", re.compile(r"\blaunch\s*\{|withContext\s*\(")),
)


def scan(project: Project, changed_only: bool = False) -> dict:
    started = time.time()
    build = parse_build(project)
    descriptors = parse_descriptors(project)
    sources = [(rel, path) for rel, path in project.files({".java", ".kt"}) if "/src/test/" not in f"/{rel}"]
    index = index_sources(project, sources)
    context = {"folia"} if any(d.get("folia_supported") for d in descriptors) else set()
    findings = []
    for rel, path in sources:
        text = read_text(path)
        local = context | ({"minimessage"} if "inimessage" in text else set())
        findings.extend(rules.check_file(rules.preprocess(rel, text), local))
    findings.extend(project_checks(project, build, descriptors, index))
    findings, suppressed = apply_suppressions(project, findings)
    findings.sort(key=lambda f: (rules.SEVERITY_ORDER[f["severity"]], f["rule"], f["file"], f["line"]))
    data = {
        "universal-plugins": __version__, "scanned_at": time.time(), "duration": round(time.time() - started, 2),
        "root": project.root.name, "build": build, "descriptors": descriptors, "index": index,
        "findings": findings, "suppressed": suppressed,
    }
    project.ensure_dir()
    write_json(project.scan_file, data)
    project.facts.write_text(render(data, limit=None), encoding="utf-8")
    if changed_only:
        _, diff = pending_changes(project)
        if diff is not None:
            data["findings_scope"] = sorted(set(diff["modified"]) | set(diff["added"]))
    return data


def parse_build(project: Project) -> dict:
    root = project.root
    gradle_files = [(rel, p) for rel, p in project.files({".kts", ".gradle"}) if Path(rel).name.startswith("build.gradle")]
    poms = [(rel, p) for rel, p in project.files({".xml"}) if Path(rel).name == "pom.xml"]
    build = {"system": None, "files": [], "modules": [], "plugins": [], "dependencies": [], "repositories": [], "java": None,
             "group": None, "version": None, "relocations": 0}
    if gradle_files or (root / "settings.gradle.kts").exists() or (root / "settings.gradle").exists():
        build["system"] = "gradle-kts" if any(r.endswith(".kts") for r, _ in gradle_files) else "gradle"
        _parse_gradle(project, gradle_files, build)
    elif poms:
        build["system"] = "maven"
        for rel, path in poms:
            _parse_pom(rel, path, build)
    build["repositories"] = sorted(set(build["repositories"]))
    return build


def _gradle_properties(root: Path) -> dict:
    props = {}
    for line in read_text(root / "gradle.properties").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            props[key.strip()] = value.strip()
    return props


def _parse_catalog(text: str) -> tuple[dict, dict]:
    section, versions, libraries, plugins = None, {}, {}, {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        header = re.match(r"\[([\w-]+)\]", line)
        if header:
            section = header.group(1)
            continue
        entry = re.match(r"([\w.-]+)\s*=\s*(.+)", line)
        if not entry:
            continue
        key, value = entry.groups()
        alias = re.sub(r"[-_]", ".", key)
        quoted = re.findall(r"\"([^\"]*)\"", value)
        if section == "versions" and quoted:
            versions[key] = quoted[0]
            continue
        ref = re.search(r"version\.ref\s*=\s*\"([^\"]+)\"|ref\s*=\s*\"([^\"]+)\"", value)
        version = versions.get(ref.group(1) or ref.group(2)) if ref else None
        explicit = re.search(r"\bversion\s*=\s*\"([^\"]+)\"", value)
        version = version or (explicit.group(1) if explicit else None)
        if section == "libraries":
            module = re.search(r"module\s*=\s*\"([^\"]+)\"", value)
            group, name = re.search(r"group\s*=\s*\"([^\"]+)\"", value), re.search(r"\bname\s*=\s*\"([^\"]+)\"", value)
            if module:
                coords = module.group(1)
            elif group and name:
                coords = f"{group.group(1)}:{name.group(1)}"
            elif quoted and value.lstrip().startswith('"'):
                parts = quoted[0].split(":")
                coords, version = ":".join(parts[:2]), parts[2] if len(parts) > 2 else version
            else:
                continue
            libraries[alias] = (coords, version)
        elif section == "plugins":
            plugin_id = re.search(r"id\s*=\s*\"([^\"]+)\"", value)
            if plugin_id:
                plugins[alias] = (plugin_id.group(1), version)
    return libraries, plugins


def _resolve(value: str | None, variables: dict) -> str | None:
    if not value or "$" not in value:
        return value
    return VAR_REF.sub(lambda m: variables.get(m.group(1), m.group(0)), value)


def _parse_gradle(project: Project, files, build: dict) -> None:
    root = project.root
    variables = _gradle_properties(root)
    libraries, catalog_plugins = _parse_catalog(read_text(root / "gradle" / "libs.versions.toml"))
    settings = read_text(root / "settings.gradle.kts") or read_text(root / "settings.gradle")
    for include in re.findall(r"include\s*\(?([^\n)]+)", settings):
        build["modules"] += [m.strip(":") for m in re.findall(r"[\"']([^\"']+)[\"']", include)]
    build["repositories"] += GRADLE_REPO.findall(settings)
    texts = [(rel, read_text(path)) for rel, path in files]
    for _, text in texts:
        for name, value in re.findall(r"(?:val|var|def)\s+(\w+)\s*(?::\s*String\s*)?=\s*[\"']([^\"'$]+)[\"']", text):
            variables.setdefault(name, value)
    seen = set()
    for rel, text in texts:
        build["files"].append(rel)
        for config, group, artifact, version in GRADLE_DEP.findall(text):
            _add_dep(build, seen, config, group, artifact, _resolve(version, variables), rel)
        for config, alias in GRADLE_CATALOG_DEP.findall(text):
            if alias in libraries:
                coords, version = libraries[alias]
                group, _, artifact = coords.partition(":")
                _add_dep(build, seen, config, group, artifact, version, rel)
        for flavor, version in DEV_BUNDLE.findall(text):
            _add_dep(build, seen, "paperweight", "io.papermc.paper" if flavor == "paper" else "dev.folia", "dev-bundle", _resolve(version, variables), rel)
        for plugin_id, version in GRADLE_PLUGIN.findall(text):
            build["plugins"].append({"id": plugin_id, "version": _resolve(version, variables) or None})
        for name, version in KOTLIN_PLUGIN.findall(text):
            build["plugins"].append({"id": f"org.jetbrains.kotlin.{name}", "version": version or None})
        for alias in CATALOG_PLUGIN.findall(text):
            if alias in catalog_plugins:
                plugin_id, version = catalog_plugins[alias]
                build["plugins"].append({"id": plugin_id, "version": version})
        build["repositories"] += GRADLE_REPO.findall(text)
        if "mavenCentral()" in text:
            build["repositories"].append("https://repo.maven.apache.org/maven2/")
        build["relocations"] += len(re.findall(r"\brelocate\s*\(?", text))
        for pattern in JAVA_VERSION:
            match = pattern.search(text)
            if match:
                build["java"] = max(build["java"] or 0, int(match.group(1)))
                break
        for key in ("group", "version"):
            match = re.search(rf"^{key}\s*=\s*[\"']([^\"']+)[\"']", text, re.M)
            if match and not build[key]:
                build[key] = match.group(1)
    build["group"] = build["group"] or variables.get("group")
    build["version"] = build["version"] or variables.get("version")
    unique = {p["id"]: p for p in build["plugins"]}
    build["plugins"] = sorted(unique.values(), key=lambda p: p["id"])


def _add_dep(build, seen, config, group, artifact, version, rel) -> None:
    key = (config, group, artifact)
    if key not in seen:
        seen.add(key)
        build["dependencies"].append({"config": config, "group": group, "artifact": artifact, "version": version, "file": rel})


def _parse_pom(rel: str, path: Path, build: dict) -> None:
    try:
        tree = ET.parse(path)
    except ET.ParseError:
        return
    for element in tree.iter():
        if isinstance(element.tag, str) and "}" in element.tag:
            element.tag = element.tag.split("}", 1)[1]
    pom = tree.getroot()
    props = {child.tag: (child.text or "").strip() for child in pom.findall("properties/*")}
    props["project.version"] = pom.findtext("version") or pom.findtext("parent/version") or ""
    props["project.groupId"] = pom.findtext("groupId") or pom.findtext("parent/groupId") or ""

    def value(text):
        return re.sub(r"\$\{([^}]+)\}", lambda m: props.get(m.group(1), m.group(0)), (text or "").strip()) or None

    build["files"].append(rel)
    build["group"] = build["group"] or value(props["project.groupId"])
    build["version"] = build["version"] or value(props["project.version"])
    build["modules"] += [m.text.strip() for m in pom.findall("modules/module") if m.text]
    build["repositories"] += [value(u.text) for u in pom.findall("repositories/repository/url") if u.text]
    build["repositories"].append("https://repo.maven.apache.org/maven2/")
    for dep in pom.findall("dependencies/dependency"):
        scope = dep.findtext("scope") or "compile"
        build["dependencies"].append({"config": scope, "group": value(dep.findtext("groupId")), "artifact": value(dep.findtext("artifactId")),
                                      "version": value(dep.findtext("version")), "file": rel})
    for plugin in pom.findall("build/plugins/plugin"):
        build["plugins"].append({"id": f"{plugin.findtext('groupId') or 'org.apache.maven.plugins'}:{plugin.findtext('artifactId')}",
                                 "version": value(plugin.findtext("version"))})
    build["relocations"] += len(pom.findall(".//relocations/relocation"))
    for key in ("maven.compiler.release", "maven.compiler.target", "java.version"):
        if props.get(key, "").isdigit():
            build["java"] = max(build["java"] or 0, int(props[key]))
            break


def parse_descriptors(project: Project) -> list[dict]:
    result = []
    for rel, path in project.files({".yml", ".json"}):
        if Path(rel).name not in DESCRIPTOR_NAMES or "/src/main/resources/" not in f"/{rel}":
            continue
        text = read_text(path)
        try:
            data = json.loads(text) if rel.endswith(".json") else yamlish.parse(text)
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        commands = data.get("commands") if isinstance(data.get("commands"), dict) else {}
        permissions = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
        deps = data.get("dependencies")
        result.append({
            "file": rel, "kind": Path(rel).stem, "name": data.get("name") or data.get("id"), "main": data.get("main"),
            "version": data.get("version"), "api_version": data.get("api-version"),
            "api_version_unquoted": bool(re.search(r"^api-version:\s*\d+\.\d*0\s*$", text, re.M)),
            "folia_supported": data.get("folia-supported") is True,
            "bootstrapper": data.get("bootstrapper"), "loader": data.get("loader"),
            "depend": _as_list(data.get("depend")) + (_paper_deps(deps, True) if isinstance(deps, dict) else []),
            "softdepend": _as_list(data.get("softdepend")) + (_paper_deps(deps, False) if isinstance(deps, dict) else []),
            "libraries": _as_list(data.get("libraries")),
            "commands": sorted(commands), "command_permissions": sorted({c.get("permission") for c in commands.values() if isinstance(c, dict) and c.get("permission")}),
            "permissions": sorted(permissions), "has_commands_key": "commands" in data,
        })
    return result


def _as_list(value) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value if v is not None]
    return [str(value)] if value else []


def _paper_deps(deps: dict, required: bool) -> list[str]:
    names = []
    for section in deps.values():
        if isinstance(section, dict):
            for name, spec in section.items():
                is_required = not isinstance(spec, dict) or spec.get("required", True) is not False
                if is_required == required:
                    names.append(name)
    return names


def index_sources(project: Project, sources) -> dict:
    packages, roles, events, integrations = Counter(), defaultdict(list), Counter(), Counter()
    storage, scheduling, fqcns = Counter(), Counter(), set()
    get_commands, permissions, lines, lang_count = set(), set(), 0, Counter()
    for rel, path in sources:
        text = read_text(path)
        lines += text.count("\n") + 1
        lang_count["Kotlin" if rel.endswith(".kt") else "Java"] += 1
        package = (PACKAGE.search(text) or [None, ""])[1]
        packages[package or "(default)"] += 1
        declarations = TYPE_DECL.findall(text)
        for _, name, _ in declarations:
            fqcns.add(f"{package}.{name}" if package else name)
        primary = declarations[0] if declarations else None
        supers = set(re.findall(r"\b([A-Z]\w+)", primary[2])) if primary else set()
        label = f"{package}.{primary[1]}" if primary and package else (primary[1] if primary else rel)
        for role in _roles(text, supers):
            roles[role].append(label)
        for _, event in (HANDLER_KT if rel.endswith(".kt") else HANDLER_JAVA).findall(text):
            events[event.rsplit(".", 1)[-1]] += 1
        for imp in set(IMPORT.findall(text)):
            for prefix, name in INTEGRATIONS.items():
                if imp.startswith(prefix + ".") or imp == prefix:
                    integrations[name] += 1
                    break
        for pattern, name in STORAGE:
            for match in pattern.finditer(text):
                storage[name or f"jdbc:{match.group(1)}"] += 1
        for name, pattern in SCHEDULING:
            scheduling[name] += len(pattern.findall(text))
        get_commands.update(GET_COMMAND.findall(text))
        permissions.update(PERMISSION.findall(text))
    if "MiniMessage" in integrations:
        integrations.pop("Adventure", None)
    return {
        "files": dict(lang_count), "lines": lines, "packages": dict(sorted(packages.items())),
        "base_packages": _base_packages(packages), "roles": {k: sorted(v) for k, v in sorted(roles.items())},
        "events": dict(events.most_common()), "integrations": sorted(integrations), "storage": sorted(storage),
        "scheduling": {k: v for k, v in scheduling.items() if v}, "classes": sorted(fqcns),
        "get_command": sorted(get_commands), "permissions_used": sorted(permissions),
    }


def _roles(text: str, supers: set[str]) -> list[str]:
    found = []
    if supers & {"JavaPlugin", "Plugin", "SuspendingJavaPlugin"} or re.search(r"^@Plugin\s*\(", text, re.M):
        found.append("plugin-main")
    if "PluginBootstrap" in supers:
        found.append("bootstrap")
    if "PluginLoader" in supers:
        found.append("loader")
    if "Listener" in supers or "@EventHandler" in text or "@Subscribe" in text:
        found.append("listener")
    if COMMAND_MARKERS.search(text):
        found.append("command")
    if "InventoryHolder" in supers or "createInventory(" in text:
        found.append("gui")
    if re.search(r"\bjdbc:|DataSource\b|PreparedStatement\b", text):
        found.append("storage")
    return found


def _base_packages(packages: Counter) -> list[str]:
    names = [p for p in packages if p != "(default)"]
    if not names:
        return []
    parts = [p.split(".") for p in names]
    common = []
    for segment in zip(*parts):
        if len(set(segment)) != 1:
            break
        common.append(segment[0])
    if len(common) >= 2:
        return [".".join(common)]
    return sorted({".".join(p[:3]) for p in parts})


def project_checks(project: Project, build: dict, descriptors: list[dict], index: dict) -> list[dict]:
    findings = []

    def add(rule, severity, file, message, anchor=None):
        lines = read_text(project.root / file).splitlines()
        line = next((i for i, text in enumerate(lines, 1) if anchor and re.search(anchor, text)), 1)
        snippet = lines[line - 1].strip()[:140] if anchor and line <= len(lines) else ""
        findings.append({"rule": rule, "severity": severity, "file": file, "line": line, "message": message, "snippet": snippet})

    classes = set(index["classes"])
    build_text = "\n".join(read_text(project.root / f) for f in build["files"])
    for d in descriptors:
        if "${" in read_text(project.root / d["file"]) and not re.search(r"expand\s*\(|filesMatching|filter\s*\(|<filtering>\s*true", build_text):
            add("DESC-UNEXPANDED-PLACEHOLDER", "low", d["file"], "descriptor uses ${...} placeholders but the build never expands resources", r"\$\{")
        if d["kind"] in ("plugin", "paper-plugin", "bungee"):
            if not d["main"]:
                add("DESC-NO-MAIN", "high", d["file"], "descriptor has no main class", r"^name:")
            elif "$" not in str(d["main"]) and classes and d["main"] not in classes:
                add("DESC-MAIN-NOT-FOUND", "high", d["file"], f"main class {d['main']} not found in sources", r"^main:")
        if d["kind"] in ("plugin", "paper-plugin"):
            if not d["api_version"]:
                add("DESC-NO-API-VERSION", "medium", d["file"], "api-version missing; server loads the plugin in legacy compatibility mode")
            elif d["api_version_unquoted"]:
                add("DESC-API-VERSION-FLOAT", "medium", d["file"], f"unquoted api-version {d['api_version']} is parsed as a number (1.20 -> 1.2); quote it", r"^api-version:")
        if d["kind"] == "paper-plugin" and d["has_commands_key"]:
            add("DESC-PAPER-COMMANDS", "high", d["file"], "paper-plugin.yml does not support `commands:`; register via LifecycleEvents.COMMANDS / Brigadier", r"^commands:")
        if d["kind"] == "plugin":
            for name in sorted(set(index["get_command"]) - set(d["commands"])):
                add("DESC-COMMAND-UNDECLARED", "high", d["file"], f"getCommand(\"{name}\") is not declared in plugin.yml and returns null", r"^commands:")
    for dep in build["dependencies"]:
        if dep["artifact"] in SERVER_APIS and dep["config"] in COMPILE_CONFIGS:
            add("BUILD-SERVER-API-BUNDLED", "high", dep["file"], f"{dep['group']}:{dep['artifact']} uses `{dep['config']}`; server APIs must be compileOnly/provided", re.escape(dep["artifact"]))
    plugin_ids = {p["id"] for p in build["plugins"]}
    shadow = any("shadow" in p for p in plugin_ids)
    shaded = [d for d in build["dependencies"] if d["config"] in ("implementation", "api", "shadow", "compile")
              and d["artifact"] not in SERVER_APIS and not d["group"].startswith("org.jetbrains")]
    if (shadow or any(p.endswith("maven-shade-plugin") for p in plugin_ids)) and shaded and not build["relocations"]:
        names = ", ".join(sorted({d["artifact"] for d in shaded})[:6])
        add("BUILD-NO-RELOCATION", "medium", shaded[0]["file"], f"shaded libraries without relocation ({names}); clashes with other plugins bundling them", re.escape(shaded[0]["artifact"]))
    if "com.github.johnrengelman.shadow" in plugin_ids:
        add("BUILD-LEGACY-SHADOW", "low", build["files"][0], "com.github.johnrengelman.shadow is abandoned; migrate to com.gradleup.shadow", r"johnrengelman")
    return findings


def apply_suppressions(project: Project, findings: list[dict]) -> tuple[list[dict], int]:
    entries = []
    for line in read_text(project.suppress_file).splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            rule, _, target = line.partition(" ")
            entries.append((rule, target.strip() or "*"))
    if not entries:
        return findings, 0

    def hidden(f):
        for rule, target in entries:
            glob, _, line = target.partition(":") if re.search(r":\d+$", target) else (target, "", "")
            if rule in ("*", f["rule"]) and fnmatch.fnmatch(f["file"], glob) and (not line or int(line) == f["line"]):
                return True
        return False

    kept = [f for f in findings if not hidden(f)]
    return kept, len(findings) - len(kept)


def render(data: dict, limit: int | None = 40) -> str:
    b, ix = data["build"], data["index"]
    out = [f"# universal-plugins facts · {data['root']} · {stamp(data['scanned_at'])}"]
    system = {"gradle-kts": "Gradle (Kotlin DSL)", "gradle": "Gradle (Groovy)", "maven": "Maven"}.get(b["system"], "unknown build")
    parts = [system]
    if b["modules"]:
        parts.append("modules: " + ", ".join(b["modules"]))
    parts.append(f"Java {b['java']}" if b["java"] else "Java ?")
    if b["group"] or b["version"]:
        parts.append(f"{b['group'] or '?'}:{b['version'] or '?'}")
    out.append("Build: " + " · ".join(parts))
    api = next((d for d in b["dependencies"] if d["artifact"] in SERVER_APIS or d["artifact"] == "dev-bundle"), None)
    if api:
        mc = mc_version_of(api["version"] or "")
        out.append(f"Platform API: {api['group']}:{api['artifact']}:{api['version']} ({api['config']})" + (f" → MC {mc}" if mc else ""))
    if b["plugins"]:
        out.append("Build plugins: " + ", ".join(f"{p['id']}{'@' + p['version'] if p['version'] else ''}" for p in b["plugins"]))
    for d in data["descriptors"]:
        bits = [f"main {d['main']}" if d["main"] else None, f"api-version {d['api_version']}" if d["api_version"] else None,
                "folia-supported" if d["folia_supported"] else None, f"bootstrapper {d['bootstrapper']}" if d["bootstrapper"] else None,
                f"depend: {', '.join(d['depend'])}" if d["depend"] else None, f"softdepend: {', '.join(d['softdepend'])}" if d["softdepend"] else None,
                f"libraries: {len(d['libraries'])}" if d["libraries"] else None]
        out.append(f"Descriptor {d['file']} ({d['name']}): " + " · ".join(x for x in bits if x))
        if d["commands"]:
            out.append(f"  commands: {', '.join(d['commands'])}")
        if d["permissions"]:
            out.append(f"  permissions: {', '.join(d['permissions'][:30])}{' …' if len(d['permissions']) > 30 else ''}")
    files = " / ".join(f"{n} {lang}" for lang, n in ix["files"].items()) or "0"
    out.append(f"Sources: {files} files, {ix['lines']} lines · base package: {', '.join(ix['base_packages']) or '?'}")
    pkgs = list(ix["packages"].items())
    shown = pkgs if len(pkgs) <= 40 else sorted(pkgs, key=lambda kv: -kv[1])[:40]
    base = ix["base_packages"][0] + "." if len(ix["base_packages"]) == 1 else ""
    out.append("Packages: " + " · ".join(f"{p.removeprefix(base) if p != base[:-1] else '(base)'} {n}" for p, n in sorted(shown))
               + (f" · …{len(pkgs) - 40} more" if len(pkgs) > 40 else ""))
    for role, names in ix["roles"].items():
        short = [n.removeprefix(base) for n in names]
        out.append(f"{role} ({len(names)}): {', '.join(short[:25])}{' …' if len(short) > 25 else ''}")
    if ix["events"]:
        out.append("Events: " + ", ".join(f"{e}×{n}" if n > 1 else e for e, n in list(ix["events"].items())[:40]))
    if ix["scheduling"]:
        out.append("Threading: " + ", ".join(f"{k} {v}" for k, v in ix["scheduling"].items()))
    if ix["storage"]:
        out.append("Storage: " + ", ".join(ix["storage"]))
    if ix["integrations"]:
        out.append("Integrations: " + ", ".join(ix["integrations"]))
    declared = {p for d in data["descriptors"] for p in d["permissions"] + d["command_permissions"]}
    undeclared = [p for p in ix["permissions_used"] if p not in declared]
    if ix["permissions_used"]:
        out.append(f"Permissions checked in code: {len(ix['permissions_used'])}" + (f" (not in descriptor: {', '.join(undeclared[:15])})" if undeclared and declared else ""))
    deps = [d for d in b["dependencies"] if not d["config"].startswith("test")]
    if deps:
        out.append("Dependencies: " + "; ".join(f"{d['config']} {d['group']}:{d['artifact']}:{d['version'] or '?'}" for d in deps))
    out.append(render_findings(data, limit))
    return "\n".join(out) + "\n"


def render_findings(data: dict, limit: int | None = 40) -> str:
    findings = data["findings"]
    scope = data.get("findings_scope")
    if scope is not None:
        findings = [f for f in findings if f["file"] in scope]
    counts = Counter(f["severity"] for f in findings)
    head = ", ".join(f"{counts[s]} {s}" for s in ("high", "medium", "low") if counts[s]) or "none"
    extra = f"; {data['suppressed']} suppressed" if data.get("suppressed") else ""
    scope_note = f" in {len(scope)} changed files" if scope is not None else ""
    out = [f"\n## Findings{scope_note}: {head}{extra}"]
    by_rule = defaultdict(list)
    for f in findings:
        by_rule[(f["severity"], f["rule"], f["message"] if f["rule"].startswith(("DESC", "BUILD", "CONC-ASYNC")) else "")].append(f)
    shown = 0
    for (severity, rule, _), items in by_rule.items():
        if limit is not None and shown >= limit:
            rest = sum(len(v) for v in by_rule.values()) - shown
            out.append(f"… {rest} more (run `upl scan --full` or read .universal-plugins/facts.md)")
            break
        message = items[0]["message"]
        out.append(f"[{severity}] {rule}: {message}")
        for f in items[: (limit - shown) if limit is not None else None]:
            snippet = f" `{f['snippet'][:100]}`" if f["snippet"] else ""
            out.append(f"  {f['file']}:{f['line']}{snippet}")
            shown += 1
    return "\n".join(out)
