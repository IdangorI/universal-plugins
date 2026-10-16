from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from universal_plugins import __version__

USER_AGENT = f"universal-plugins-claude-plugin/{__version__}"
CACHE_DIR = Path(os.environ.get("UNIVERSAL_PLUGINS_CACHE") or Path.home() / ".cache" / "universal-plugins")
COLOR_CODES = re.compile(r"§[0-9a-fk-orx]|\x1b\[[0-9;]*m", re.IGNORECASE)


class CliError(Exception):
    pass


def strip_colors(text: str) -> str:
    return COLOR_CODES.sub("", text)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def http_get(url: str, ttl: float = 0, timeout: float = 20) -> bytes:
    cached = CACHE_DIR / "http" / hashlib.sha1(url.encode()).hexdigest()
    if ttl and cached.exists() and time.time() - cached.stat().st_mtime < ttl:
        return cached.read_bytes()
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read()
    except urllib.error.HTTPError as e:
        raise CliError(f"HTTP {e.code} for {url}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        if cached.exists():
            return cached.read_bytes()
        raise CliError(f"network error for {url}: {e}") from None
    if ttl:
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(data)
    return data


def http_json(url: str, ttl: float = 0):
    return json.loads(http_get(url, ttl))


def download(url: str, dest: Path, digests: dict[str, str] | None = None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    hashers = {name: hashlib.new(name) for name in (digests or {})}
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with urllib.request.urlopen(request, timeout=60) as response, open(tmp, "wb") as out:
            while chunk := response.read(1 << 16):
                out.write(chunk)
                for h in hashers.values():
                    h.update(chunk)
    except (urllib.error.URLError, OSError) as e:
        tmp.unlink(missing_ok=True)
        curl = which("curl", "curl.exe")
        if not curl or "CERTIFICATE" not in str(e).upper():
            raise CliError(f"download failed for {url}: {e}") from None
        proc = subprocess.run([curl, "-fsSL", "-A", USER_AGENT, "-o", str(tmp), url], capture_output=True, text=True)
        if proc.returncode:
            raise CliError(f"download failed for {url}: {proc.stderr.strip() or e}") from None
        data = tmp.read_bytes()
        for h in hashers.values():
            h.update(data)
    for name, expected in (digests or {}).items():
        if hashers[name].hexdigest().lower() != expected.lower():
            tmp.unlink(missing_ok=True)
            raise CliError(f"{name} mismatch for {url}")
    os.replace(tmp, dest)
    return dest


_QUALIFIERS = (("alpha", 0), ("beta", 1), ("pre", 2), ("rc", 2), ("snapshot", 3))


def version_key(version: str) -> tuple:
    match = re.match(r"\d+(?:\.\d+)*", version)
    head = tuple(int(x) for x in match.group().split(".")) if match else ()
    rest = (version[match.end():] if match else version).lower()
    rank = next((r for q, r in _QUALIFIERS if q in rest), 4)
    if re.search(r"\.build\.\d+", rest) and rank in (1, 4):
        rank = 4
    tail = tuple(int(x) for x in re.findall(r"\d+", rest))
    return head, rank, tail


def is_stable(version: str) -> bool:
    return version_key(version)[1] >= 3


def mc_version_of(api_version: str) -> str | None:
    match = re.match(r"(\d+\.\d+(?:\.\d+)?)", api_version or "")
    return match.group(1) if match else None


def ago(timestamp: float) -> str:
    delta = max(0, time.time() - timestamp)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if delta >= size:
            return f"{int(delta // size)}{unit} ago"
    return "just now"


def stamp(timestamp: float | None = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp or time.time()))


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return bool(ok) and code.value == 259
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        return
    import signal

    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def spawn_detached(cmd: list[str], cwd: Path, log_path: Path, env: dict | None = None) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "wb") as log:
        kwargs = dict(cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env)
        if os.name != "nt":
            return subprocess.Popen(cmd, start_new_session=True, **kwargs).pid
        base = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        try:
            return subprocess.Popen(cmd, creationflags=base | 0x01000000, **kwargs).pid
        except OSError:
            return subprocess.Popen(cmd, creationflags=base, **kwargs).pid


def wait_until(predicate, timeout: float, interval: float = 0.25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(interval)
    return predicate()


def port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def free_port(preferred: int, avoid: set[int] | None = None) -> int:
    for port in range(preferred, preferred + 200):
        if port not in (avoid or set()) and port_free(port):
            return port
    raise CliError(f"no free port near {preferred}")


def which(*names: str) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def java_major(java: str) -> int | None:
    try:
        out = subprocess.run([java, "-version"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r'version "(\d+)(?:\.(\d+))?', out.stderr + out.stdout)
    if not match:
        return None
    major = int(match.group(1))
    return int(match.group(2)) if major == 1 and match.group(2) else major


def _java_homes() -> list[Path]:
    exe = "java.exe" if os.name == "nt" else "java"
    roots = [Path.home() / ".jdks", Path.home() / ".gradle" / "jdks", Path.home() / ".sdkman" / "candidates" / "java"]
    if os.name == "nt":
        for base in {os.environ.get("ProgramFiles", "C:/Program Files"), os.environ.get("ProgramW6432", "C:/Program Files")}:
            roots += [Path(base) / v for v in ("Java", "Eclipse Adoptium", "Zulu", "Microsoft", "Amazon Corretto", "BellSoft",
                                                 "Semeru", "OpenJDK", "GraalVM")]
    elif os.name == "posix":
        roots += [Path("/usr/lib/jvm"), Path("/Library/Java/JavaVirtualMachines"), Path("/opt/java")]
    found = []
    for root in roots:
        if root.is_dir():
            found += sorted(root.glob(f"*/bin/{exe}")) + sorted(root.glob(f"*/Contents/Home/bin/{exe}"))
    return found


def find_java(minimum: int, preferred: str | None = None) -> tuple[str | None, int | None]:
    """The first Java at least `minimum`: `preferred`, then JAVA_HOME, PATH and the usual JDK install folders."""
    exe = "java.exe" if os.name == "nt" else "java"
    candidates = [preferred, os.environ.get("JAVA_HOME") and str(Path(os.environ["JAVA_HOME"]) / "bin" / exe), which("java")]
    candidates += [str(p) for p in _java_homes()]
    best: tuple[str | None, int | None] = (None, None)
    seen = set()
    for candidate in candidates:
        if not candidate or candidate in seen or not Path(candidate).exists():
            continue
        seen.add(candidate)
        major = java_major(candidate)
        if major and major >= minimum:
            return candidate, major
        if major and (best[1] or 0) < major:
            best = (candidate, major)
    return None, best[1]


def truncate(text: str, limit: int = 160) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"
