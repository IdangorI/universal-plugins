from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

from universal_plugins.project import Project
from universal_plugins.util import CliError, http_get, http_json, is_stable, mc_version_of, read_json, version_key, write_json

FILL = "https://fill.papermc.io/v3/projects"
CENTRAL = "https://repo.maven.apache.org/maven2/"
PAPER_REPO = "https://repo.papermc.io/repository/maven-public/"
PLUGIN_PORTAL = "https://plugins.gradle.org/m2/"
TTL = 6 * 3600


def fill_versions(project: str, ttl: float = TTL) -> list[dict]:
    data = http_json(f"{FILL}/{project}/versions", ttl)
    return [entry["version"] | {"builds": entry.get("builds", [])} for entry in data.get("versions", [])]


def fill_builds(project: str, version: str, ttl: float = 600) -> list[dict]:
    return http_json(f"{FILL}/{project}/versions/{version}/builds", ttl)


def latest_supported(project: str) -> dict | None:
    versions = [v for v in fill_versions(project) if v.get("builds")]
    releases = [v for v in versions if not re.search(r"-(?:rc|pre)", v["id"])]
    supported = [v for v in releases if v.get("support", {}).get("status") == "SUPPORTED"]
    return (supported or releases or versions or [None])[0]


def pick_build(builds: list[dict], channel: str = "stable") -> dict | None:
    if not builds:
        return None
    ordered = sorted(builds, key=lambda b: b["id"], reverse=True)
    if channel == "stable":
        stable = [b for b in ordered if b.get("channel") in ("STABLE", "RECOMMENDED")]
        if stable:
            return stable[0]
    return ordered[0]


def platform_report(platform: str, mc: str | None) -> list[str]:
    lines = []
    try:
        versions = {v["id"]: v for v in fill_versions(platform)}
        newest = latest_supported(platform)
    except CliError as e:
        return [f"{platform}: version data unavailable ({e})"]
    if newest:
        lines.append(f"{platform} newest supported: {newest['id']} (Java {newest.get('java', {}).get('version', {}).get('minimum', '?')}+)")
    if mc:
        target = versions.get(mc)
        if not target:
            lines.append(f"project targets MC {mc}: not published for {platform}")
        else:
            status = target.get("support", {}).get("status", "?")
            java = target.get("java", {}).get("version", {}).get("minimum")
            end = target.get("support", {}).get("end")
            lines.append(f"project targets MC {mc}: {status}{' since ' + end if end and status != 'SUPPORTED' else ''}, needs Java {java or '?'}+")
    return lines


def maven_versions(repo: str, group: str, artifact: str) -> list[str]:
    url = f"{repo.rstrip('/')}/{group.replace('.', '/')}/{artifact}/maven-metadata.xml"
    try:
        root = ET.fromstring(http_get(url, TTL, timeout=10))
    except (CliError, ET.ParseError):
        return []
    return [v.text.strip() for v in root.iter("version") if v.text]


def latest_of(versions: list[str], current: str | None) -> tuple[str | None, str | None]:
    candidates = [v for v in versions if version_key(v)[1] > 0]
    stable = [v for v in candidates if is_stable(v)]
    best_stable = max(stable, key=version_key) if stable else None
    best_any = max(candidates, key=version_key) if candidates else None
    if current and not is_stable(current) and best_any:
        return best_any, None
    return best_stable or best_any, best_any if best_any != best_stable else None


def check_dependencies(project: Project, scan: dict, refresh: bool = False) -> dict:
    cached = read_json(project.dir / "deps.json")
    if cached and not refresh and cached.get("scanned_at") == scan["scanned_at"] and time.time() - cached["checked_at"] < TTL:
        return cached
    build = scan["build"]
    repos = list(dict.fromkeys([*build["repositories"], CENTRAL, PAPER_REPO]))
    targets = [d for d in build["dependencies"] if d["version"] and "$" not in d["version"] and not d["config"].startswith("test")]
    plugins = [p for p in build["plugins"] if p["version"] and "." in p["id"] and ":" not in p["id"]]

    def lookup_dep(dep):
        for repo in repos:
            found = maven_versions(repo, dep["group"], dep["artifact"])
            if found:
                return dep, found, repo
        return dep, [], None

    def lookup_plugin(plugin):
        return plugin, maven_versions(PLUGIN_PORTAL, plugin["id"], f"{plugin['id']}.gradle.plugin")

    with ThreadPoolExecutor(max_workers=8) as pool:
        dep_results = list(pool.map(lookup_dep, targets))
        plugin_results = list(pool.map(lookup_plugin, plugins))
    rows = []
    for dep, found, repo in dep_results:
        latest, newer_pre = latest_of(found, dep["version"])
        rows.append({"coord": f"{dep['group']}:{dep['artifact']}", "config": dep["config"], "current": dep["version"],
                     "latest": latest, "pre": newer_pre, "repo": repo, "status": _status(dep["version"], latest)})
    for plugin, found in plugin_results:
        latest, newer_pre = latest_of(found, plugin["version"])
        rows.append({"coord": plugin["id"], "config": "gradle-plugin", "current": plugin["version"], "latest": latest,
                     "pre": newer_pre, "repo": "plugin-portal" if found else None, "status": _status(plugin["version"], latest)})
    api = next((d for d in build["dependencies"] if d["artifact"] in ("paper-api", "folia-api", "dev-bundle", "spigot-api")), None)
    platform = "folia" if api and "folia" in (api["group"] + api["artifact"]) else "paper"
    mc = mc_version_of(api["version"]) if api and api["version"] else None
    report = {"checked_at": time.time(), "scanned_at": scan["scanned_at"], "rows": rows,
              "platform": platform_report(platform, mc), "java_note": _java_note(build, platform, mc)}
    project.ensure_dir()
    write_json(project.dir / "deps.json", report)
    return report


def _status(current: str | None, latest: str | None) -> str:
    if not latest:
        return "unknown"
    if current == latest:
        return "current"
    return "outdated" if version_key(latest) > version_key(current or "") else "ahead"


def _java_note(build: dict, platform: str, mc: str | None) -> str | None:
    if not mc or not build.get("java"):
        return None
    try:
        target = next((v for v in fill_versions(platform) if v["id"] == mc), None)
    except CliError:
        return None
    minimum = target and target.get("java", {}).get("version", {}).get("minimum")
    if minimum and build["java"] < minimum:
        return f"toolchain Java {build['java']} is below the Java {minimum} that MC {mc} API jars are compiled for; compilation will fail"
    return None


def render_report(report: dict) -> str:
    out = ["## Versions (live)"]
    out += [f"- {line}" for line in report["platform"]]
    if report.get("java_note"):
        out.append(f"- [high] {report['java_note']}")
    order = {"outdated": 0, "unknown": 1, "ahead": 2, "current": 3}
    for row in sorted(report["rows"], key=lambda r: (order[r["status"]], r["coord"])):
        latest = row["latest"] or "?"
        pre = f" (newer pre-release {row['pre']})" if row["pre"] else ""
        mark = {"outdated": "↑", "current": "=", "ahead": "!", "unknown": "?"}[row["status"]]
        out.append(f"{mark} {row['coord']} [{row['config']}] {row['current']} → {latest}{pre}")
    out.append("legend: ↑ outdated, = current, ? not found in declared repos, ! newer than latest published")
    return "\n".join(out)
