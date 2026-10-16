from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from universal_plugins import __version__
from universal_plugins.util import read_json, write_json

SETTINGS_FILES = ("settings.gradle.kts", "settings.gradle")
BUILD_FILES = ("build.gradle.kts", "build.gradle", "pom.xml")
DESCRIPTOR_NAMES = ("plugin.yml", "paper-plugin.yml", "bungee.yml", "velocity-plugin.json")
SKIP_DIRS = {".git", ".gradle", ".idea", ".vscode", ".universal-plugins", ".kotlin", "build", "target", "out", "node_modules", "run", "bin", "logs"}
TRACKED_SUFFIXES = {".java", ".kt", ".kts", ".gradle", ".xml", ".yml", ".yaml", ".json", ".properties", ".toml"}
MAX_TRACKED_BYTES = 2 << 20
GITIGNORE = ("server/", "server.json", "servers/", "bots/", "bots.json", "client.json", "shots/", "config.json", "build.log", "deps.json",
             "cache/")


class Project:
    def __init__(self, root: Path):
        self.root = root
        self.dir = root / ".universal-plugins"
        self.analysis = self.dir / "ANALYSIS.md"
        self.facts = self.dir / "facts.md"
        self.scan_file = self.dir / "scan.json"
        self.state_file = self.dir / "state.json"
        self.server_file = self.dir / "server.json"
        self.suppress_file = self.dir / "suppress.txt"
        self.config_file = self.dir / "config.json"

    @classmethod
    def locate(cls, start: str | None = None) -> "Project":
        override = os.environ.get("UNIVERSAL_PLUGINS_PROJECT")
        if override:
            return cls(Path(override).resolve())
        cur = Path(start or os.getcwd()).resolve()
        chain = [cur, *cur.parents]
        for d in chain:
            if (d / ".universal-plugins").is_dir() and d != Path.home():
                return cls(d)
        for names in (SETTINGS_FILES, BUILD_FILES):
            for d in chain:
                if any((d / n).is_file() for n in names):
                    return cls(d)
        return cls(cur)

    def ensure_dir(self) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        ignore = self.dir / ".gitignore"
        present = ignore.read_text(encoding="utf-8").split() if ignore.exists() else []
        missing = [entry for entry in GITIGNORE if entry not in present]
        if missing:
            ignore.write_text("\n".join(present + missing) + "\n", encoding="utf-8")
        return self.dir

    def rel(self, path: Path | str) -> str:
        try:
            return Path(path).resolve().relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def files(self, suffixes: set[str] | None = None):
        suffixes = suffixes or TRACKED_SUFFIXES
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(filenames):
                if Path(name).suffix in suffixes:
                    path = Path(dirpath) / name
                    yield path.relative_to(self.root).as_posix(), path

    def is_minecraft(self) -> bool:
        if self.dir.is_dir():
            return True
        markers = ("paper-api", "spigot-api", "bukkit", "velocity-api", "bungeecord-api", "folia-api", "paperweight")
        for name in BUILD_FILES + ("gradle/libs.versions.toml",):
            path = self.root / name
            if path.is_file() and any(m in path.read_text(encoding="utf-8", errors="ignore").lower() for m in markers):
                return True
        return any(any(self.root.glob(f"{prefix}src/main/resources/{d}")) for prefix in ("", "*/", "*/*/") for d in DESCRIPTOR_NAMES)


def fingerprint(project: Project, previous: dict | None = None) -> dict:
    previous = previous or {}
    result = {}
    for rel, path in project.files():
        try:
            st = path.stat()
        except OSError:
            continue
        if st.st_size > MAX_TRACKED_BYTES:
            continue
        old = previous.get(rel)
        if old and old["m"] == st.st_mtime_ns and old["s"] == st.st_size:
            result[rel] = old
            continue
        digest = hashlib.sha1(path.read_bytes()).hexdigest()[:16]
        result[rel] = {"m": st.st_mtime_ns, "s": st.st_size, "h": digest}
    return result


def changes(old: dict, new: dict) -> dict[str, list[str]]:
    return {
        "modified": sorted(k for k in new if k in old and old[k]["h"] != new[k]["h"]),
        "added": sorted(k for k in new if k not in old),
        "removed": sorted(k for k in old if k not in new),
    }


def load_state(project: Project) -> dict | None:
    return read_json(project.state_file)


def save_snapshot(project: Project) -> dict:
    state = load_state(project) or {}
    files = fingerprint(project, state.get("files"))
    state = {"universal-plugins": __version__, "snapshot_at": time.time(), "files": files}
    project.ensure_dir()
    write_json(project.state_file, state)
    return state


def pending_changes(project: Project) -> tuple[dict | None, dict[str, list[str]] | None]:
    state = load_state(project)
    if not state:
        return None, None
    current = fingerprint(project, state.get("files"))
    diff = changes(state.get("files", {}), current)
    if any(diff.values()):
        return state, diff
    if current != state.get("files"):
        state["files"] = current
        write_json(project.state_file, state)
    return state, diff
