from __future__ import annotations

import os
import re
import subprocess
import time
import zipfile
from collections import defaultdict
from pathlib import Path

from universal_plugins.project import DESCRIPTOR_NAMES, Project
from universal_plugins.util import CliError, which

JAVAC = re.compile(r"^(?P<file>.+?\.java):(?P<line>\d+): (?P<level>error|warning): (?P<msg>.*)$")
KOTLIN = re.compile(r"^(?P<level>[ew]): (?:file:/+)?(?P<file>.+?\.kts?):(?P<line>\d+):\d+ (?P<msg>.*)$")
MAVEN = re.compile(r"^\[(?P<level>ERROR|WARNING)\] (?P<file>.+?\.(?:java|kt)):\[(?P<line>\d+),\d+\] (?P<msg>.*)$")
LINT_INIT = """allprojects {
    tasks.withType(JavaCompile).configureEach {
        options.deprecation = true
        options.compilerArgs.addAll(['-Xlint:deprecation', '-Xlint:removal'])
    }
}
"""


def build_command(project: Project, tasks: list[str] | None, lint: bool, skip_tests: bool, clean: bool, scan: dict | None) -> list[str]:
    root = project.root
    if (root / "pom.xml").exists() and not any((root / n).exists() for n in ("build.gradle.kts", "build.gradle", "settings.gradle.kts", "settings.gradle")):
        wrapper = root / ("mvnw.cmd" if os.name == "nt" else "mvnw")
        mvn = str(wrapper) if wrapper.exists() else which("mvn", "mvn.cmd")
        if not mvn:
            raise CliError("Maven not found (no mvnw and no mvn on PATH)")
        cmd = [mvn, "-B"] + (["clean"] if clean else []) + (tasks or ["package"])
        if lint:
            cmd += ["-Dmaven.compiler.showDeprecation=true", "-Dmaven.compiler.showWarnings=true"]
        return cmd + (["-DskipTests"] if skip_tests else [])
    wrapper = root / ("gradlew.bat" if os.name == "nt" else "gradlew")
    gradle = str(wrapper) if wrapper.exists() else which("gradle", "gradle.bat")
    if not gradle:
        raise CliError("Gradle not found (no gradlew and no gradle on PATH)")
    if not tasks:
        tasks = ["build"]
        if scan and any("shadow" in p["id"] for p in scan["build"]["plugins"]):
            tasks.append("shadowJar")
    cmd = [gradle, "--console=plain", "--warning-mode=summary"] + (["clean"] if clean else []) + tasks
    if skip_tests:
        cmd += ["-x", "test"]
    if lint:
        init = project.ensure_dir() / "cache" / "lint.init.gradle"
        init.parent.mkdir(parents=True, exist_ok=True)
        init.write_text(LINT_INIT, encoding="utf-8")
        cmd += ["--init-script", str(init), "--rerun-tasks"]
    return cmd


def run_build(project: Project, cmd: list[str], timeout: int) -> dict:
    log_path = project.ensure_dir() / "build.log"
    started = time.time()
    try:
        proc = subprocess.run(cmd, cwd=project.root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        output, code = proc.stdout + proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as e:
        parts = [p.decode("utf-8", "replace") if isinstance(p, bytes) else p for p in (e.stdout, e.stderr) if p]
        output, code = "".join(parts) + f"\nuniversal-plugins: build timed out after {timeout}s", -1
    log_path.write_text(output, encoding="utf-8")
    return {"ok": code == 0, "code": code, "seconds": round(time.time() - started, 1), "output": output,
            "artifacts": find_artifacts(project, since=started - 1)}


def parse_output(project: Project, output: str) -> dict:
    errors, deprecations, warnings = [], defaultdict(list), defaultdict(list)
    for line in output.splitlines():
        match = JAVAC.match(line) or KOTLIN.match(line) or MAVEN.match(line)
        if not match:
            continue
        level = match.group("level").lower()[0]
        location = f"{_rel(project, match.group('file'))}:{match.group('line')}"
        message = match.group("msg").strip()
        if level == "e":
            errors.append(f"{location} {message}")
        elif "deprecat" in message.lower() or "[removal]" in message:
            deprecations[re.sub(r"^\[(?:deprecation|removal)\]\s*", "", message)].append(location)
        else:
            warnings[message].append(location)
    failure = []
    if "* What went wrong:" in output:
        block = output.split("* What went wrong:", 1)[1].split("* Try:", 1)[0]
        failure = [l for l in block.strip().splitlines() if l.strip()][:15]
    return {"errors": list(dict.fromkeys(errors)), "deprecations": deprecations, "warnings": warnings, "failure": failure}


def _rel(project: Project, file: str) -> str:
    path = Path(file.replace("\\", "/"))
    if re.match(r"^/[a-zA-Z]:/", str(path).replace("\\", "/")):
        path = Path(str(path)[1:])
    try:
        return path.resolve().relative_to(project.root).as_posix()
    except (ValueError, OSError):
        return file


def find_artifacts(project: Project, since: float = 0) -> list[dict]:
    found = []
    for pattern in ("build/libs/*.jar", "*/build/libs/*.jar", "*/*/build/libs/*.jar", "target/*.jar", "*/target/*.jar"):
        for jar in project.root.glob(pattern):
            name = jar.name
            if any(tag in name for tag in ("-sources", "-javadoc", "-dev.jar", "-plain")) or name.startswith("original-"):
                continue
            stat = jar.stat()
            if stat.st_mtime < since:
                continue
            descriptor = plugin_descriptor(jar)
            if descriptor:
                found.append({"path": jar, "name": descriptor[1], "kind": descriptor[0], "size": stat.st_size, "mtime": stat.st_mtime})
    found.sort(key=lambda a: (a["mtime"], a["size"]), reverse=True)
    return found


def plugin_descriptor(jar: Path) -> tuple[str, str] | None:
    try:
        with zipfile.ZipFile(jar) as z:
            names = set(z.namelist())
            for descriptor in DESCRIPTOR_NAMES:
                if descriptor in names:
                    text = z.read(descriptor).decode("utf-8", "replace")
                    match = re.search(r'^name:\s*["\']?([^"\'\n]+)', text, re.M) or re.search(r'"id"\s*:\s*"([^"]+)"', text)
                    return descriptor, match.group(1).strip() if match else jar.stem
    except (zipfile.BadZipFile, OSError):
        return None
    return None


def pick_artifact(artifacts: list[dict]) -> dict | None:
    if not artifacts:
        return None
    newest = artifacts[0]["mtime"]
    recent = [a for a in artifacts if newest - a["mtime"] < 120]
    shaded = [a for a in recent if re.search(r"-all\.jar$|-shaded\.jar$", a["path"].name)]
    return (shaded or sorted(recent, key=lambda a: a["size"], reverse=True))[0]


def render(project: Project, result: dict, parsed: dict) -> str:
    out = [f"build {'OK' if result['ok'] else 'FAILED'} in {result['seconds']}s (full log: .universal-plugins/build.log)"]
    if parsed["errors"]:
        out.append(f"errors ({len(parsed['errors'])}):")
        out += [f"  {e}" for e in parsed["errors"][:40]]
    elif not result["ok"]:
        out += [f"  {l}" for l in parsed["failure"]] or [f"  {l}" for l in result["output"].strip().splitlines()[-25:]]
    if parsed["deprecations"]:
        out.append(f"deprecated API uses ({sum(len(v) for v in parsed['deprecations'].values())}):")
        for message, locations in sorted(parsed["deprecations"].items(), key=lambda kv: -len(kv[1])):
            more = f" +{len(locations) - 3}" if len(locations) > 3 else ""
            out.append(f"  {message} @ {', '.join(locations[:3])}{more}")
    if parsed["warnings"]:
        out.append(f"other compiler warnings: {sum(len(v) for v in parsed['warnings'].values())}")
        for message, locations in list(parsed["warnings"].items())[:10]:
            out.append(f"  {message[:140]} @ {locations[0]}{' +' + str(len(locations) - 1) if len(locations) > 1 else ''}")
    for artifact in result["artifacts"][:4]:
        out.append(f"artifact: {project.rel(artifact['path'])} ({artifact['kind']} name={artifact['name']}, {artifact['size'] // 1024} KiB)")
    return "\n".join(out)
