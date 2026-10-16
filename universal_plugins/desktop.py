from __future__ import annotations

import os
import struct
import subprocess
import sys
import time
import zlib
from dataclasses import dataclass

from universal_plugins.util import CliError, which

SCANCODES = {
    "esc": 0x01, "1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06, "6": 0x07, "7": 0x08, "8": 0x09, "9": 0x0A,
    "0": 0x0B, "-": 0x0C, "=": 0x0D, "backspace": 0x0E, "tab": 0x0F, "q": 0x10, "w": 0x11, "e": 0x12, "r": 0x13,
    "t": 0x14, "y": 0x15, "u": 0x16, "i": 0x17, "o": 0x18, "p": 0x19, "[": 0x1A, "]": 0x1B, "enter": 0x1C,
    "ctrl": 0x1D, "a": 0x1E, "s": 0x1F, "d": 0x20, "f": 0x21, "g": 0x22, "h": 0x23, "j": 0x24, "k": 0x25, "l": 0x26,
    ";": 0x27, "'": 0x28, "`": 0x29, "shift": 0x2A, "\\": 0x2B, "z": 0x2C, "x": 0x2D, "c": 0x2E, "v": 0x2F,
    "b": 0x30, "n": 0x31, "m": 0x32, ",": 0x33, ".": 0x34, "/": 0x35, "alt": 0x38, "space": 0x39, "f1": 0x3B,
    "f2": 0x3C, "f3": 0x3D, "f4": 0x3E, "f5": 0x3F, "f6": 0x40, "f7": 0x41, "f8": 0x42, "f9": 0x43, "f10": 0x44,
    "f11": 0x57, "f12": 0x58, "up": 0xE048, "left": 0xE04B, "right": 0xE04D, "down": 0xE050, "home": 0xE047,
    "end": 0xE04F, "pageup": 0xE049, "pagedown": 0xE051, "delete": 0xE053, "insert": 0xE052,
}
ALIASES = {"escape": "esc", "return": "enter", "control": "ctrl", "lshift": "shift", "del": "delete", "slash": "/"}
XDOTOOL_NAMES = {
    "esc": "Escape", "enter": "Return", "backspace": "BackSpace", "tab": "Tab", "ctrl": "Control_L", "shift": "Shift_L",
    "alt": "Alt_L", "space": "space", "up": "Up", "down": "Down", "left": "Left", "right": "Right", "home": "Home",
    "end": "End", "pageup": "Prior", "pagedown": "Next", "delete": "Delete", "insert": "Insert", "-": "minus",
    "=": "equal", "[": "bracketleft", "]": "bracketright", ";": "semicolon", "'": "apostrophe", "`": "grave",
    "\\": "backslash", ",": "comma", ".": "period", "/": "slash",
}


@dataclass
class Window:
    handle: int
    pid: int
    title: str


@dataclass
class Frame:
    width: int
    height: int
    rgb: bytes

    def region(self, x: int, y: int, w: int, h: int, step: int) -> "Frame":
        x, y = max(0, min(x, self.width - 1)), max(0, min(y, self.height - 1))
        w, h = max(1, min(w, self.width - x)), max(1, min(h, self.height - y))
        stride = self.width * 3
        rows = []
        for row in range(y, y + h, step):
            line = self.rgb[row * stride + x * 3: row * stride + (x + w) * 3]
            if step > 1:
                picked = bytearray(len(line[0::3 * step]) * 3)
                for channel in range(3):
                    picked[channel::3] = line[channel::3 * step]
                line = bytes(picked)
            rows.append(line)
        return Frame(len(rows[0]) // 3, len(rows), b"".join(rows))

    def is_blank(self) -> bool:
        sample = self.rgb[:: max(1, len(self.rgb) // 4096)]
        return max(sample, default=0) < 8

    def png(self) -> bytes:
        stride = self.width * 3
        raw = b"".join(b"\x00" + self.rgb[y * stride:(y + 1) * stride] for y in range(self.height))

        def chunk(tag: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def key_name(name: str) -> str:
    name = name.strip().lower()
    name = ALIASES.get(name, name)
    if name not in SCANCODES:
        raise CliError(f"unknown key {name!r}; known: {', '.join(sorted(SCANCODES))}")
    return name


class Desktop:
    def game_windows(self) -> list[Window]:
        raise NotImplementedError

    def client_rect(self, window: Window) -> tuple[int, int, int, int]:
        raise NotImplementedError

    def focus(self, window: Window) -> None:
        raise NotImplementedError

    def keys(self, names: list[str], hold: float = 0.05) -> None:
        raise NotImplementedError

    def type_text(self, text: str) -> None:
        raise NotImplementedError

    def click(self, x: int, y: int, right: bool = False, shift: bool = False) -> None:
        raise NotImplementedError

    def hover(self, x: int, y: int) -> None:
        raise NotImplementedError

    def move_relative(self, dx: int, dy: int) -> None:
        raise NotImplementedError

    def capture(self, window: Window) -> Frame:
        raise NotImplementedError

    def close(self, window: Window) -> None:
        raise NotImplementedError


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _MouseInput(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _KeybdInput(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _HardwareInput(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _InputUnion(ctypes.Union):
        _fields_ = [("mi", _MouseInput), ("ki", _KeybdInput), ("hi", _HardwareInput)]

    class _Input(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _InputUnion)]

    class _BitmapInfoHeader(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                    ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    class WindowsDesktop(Desktop):
        KEYUP, UNICODE, SCANCODE, EXTENDED = 0x2, 0x4, 0x8, 0x1
        MOVE, LEFTDOWN, LEFTUP, RIGHTDOWN, RIGHTUP = 0x1, 0x2, 0x4, 0x8, 0x10

        def __init__(self):
            self.user32 = ctypes.WinDLL("user32", use_last_error=True)
            self.gdi32 = ctypes.WinDLL("gdi32")
            self.kernel32 = ctypes.WinDLL("kernel32")
            u, g = self.user32, self.gdi32
            handle, hwnd, hdc = ctypes.c_void_p, wintypes.HWND, wintypes.HDC
            for fn, args, res in (
                (u.GetDC, [hwnd], hdc), (u.ReleaseDC, [hwnd, hdc], ctypes.c_int),
                (u.PrintWindow, [hwnd, hdc, wintypes.UINT], wintypes.BOOL),
                (u.GetClientRect, [hwnd, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
                (u.ClientToScreen, [hwnd, ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
                (u.GetWindowThreadProcessId, [hwnd, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
                (u.GetClassNameW, [hwnd, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
                (u.GetWindowTextW, [hwnd, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
                (u.IsWindowVisible, [hwnd], wintypes.BOOL), (u.IsIconic, [hwnd], wintypes.BOOL),
                (u.ShowWindow, [hwnd, ctypes.c_int], wintypes.BOOL), (u.BringWindowToTop, [hwnd], wintypes.BOOL),
                (u.SetForegroundWindow, [hwnd], wintypes.BOOL), (u.GetForegroundWindow, [], hwnd),
                (u.AttachThreadInput, [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL], wintypes.BOOL),
                (u.EnumWindows, [_WNDENUMPROC, wintypes.LPARAM], wintypes.BOOL),
                (u.SendInput, [wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int], wintypes.UINT),
                (u.SetCursorPos, [ctypes.c_int, ctypes.c_int], wintypes.BOOL),
                (u.PostMessageW, [hwnd, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL),
                (g.CreateCompatibleDC, [hdc], hdc), (g.CreateCompatibleBitmap, [hdc, ctypes.c_int, ctypes.c_int], handle),
                (g.SelectObject, [hdc, handle], handle), (g.DeleteObject, [handle], wintypes.BOOL),
                (g.DeleteDC, [hdc], wintypes.BOOL),
                (g.BitBlt, [hdc, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, hdc, ctypes.c_int, ctypes.c_int,
                            wintypes.DWORD], wintypes.BOOL),
                (g.GetDIBits, [hdc, handle, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                               ctypes.POINTER(_BitmapInfoHeader), wintypes.UINT], ctypes.c_int),
            ):
                fn.argtypes, fn.restype = args, res
            try:
                u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
                u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            except AttributeError:
                u.SetProcessDPIAware()

        def game_windows(self) -> list[Window]:
            found = []

            def visit(hwnd, _):
                if self.user32.IsWindowVisible(hwnd):
                    cls = ctypes.create_unicode_buffer(64)
                    self.user32.GetClassNameW(hwnd, cls, 64)
                    if cls.value.startswith(("GLFW", "SDL")):
                        title = ctypes.create_unicode_buffer(256)
                        self.user32.GetWindowTextW(hwnd, title, 256)
                        pid = wintypes.DWORD()
                        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                        found.append(Window(int(hwnd), pid.value, title.value))
                return True

            self.user32.EnumWindows(_WNDENUMPROC(visit), 0)
            return found

        def client_rect(self, window: Window) -> tuple[int, int, int, int]:
            rect, origin = wintypes.RECT(), wintypes.POINT(0, 0)
            if not self.user32.GetClientRect(window.handle, ctypes.byref(rect)):
                raise CliError("game window is gone")
            self.user32.ClientToScreen(window.handle, ctypes.byref(origin))
            return origin.x, origin.y, rect.right, rect.bottom

        def focus(self, window: Window) -> None:
            u = self.user32
            if u.IsIconic(window.handle):
                u.ShowWindow(window.handle, 9)
            if u.GetForegroundWindow() == window.handle:
                return
            current = u.GetWindowThreadProcessId(u.GetForegroundWindow(), None)
            me = self.kernel32.GetCurrentThreadId()
            u.AttachThreadInput(me, current, True)
            u.BringWindowToTop(window.handle)
            u.SetForegroundWindow(window.handle)
            u.AttachThreadInput(me, current, False)
            if u.GetForegroundWindow() != window.handle:
                self._send([self._vk(0x12, False), self._vk(0x12, True)])
                u.SetForegroundWindow(window.handle)
            deadline = time.time() + 2
            while u.GetForegroundWindow() != window.handle:
                if time.time() > deadline:
                    raise CliError("could not bring the game window to the foreground")
                time.sleep(0.05)
            time.sleep(0.15)

        def _send(self, inputs: list) -> None:
            array = (_Input * len(inputs))(*inputs)
            self.user32.SendInput(len(inputs), array, ctypes.sizeof(_Input))

        @staticmethod
        def _vk(code: int, up: bool):
            return _Input(1, _InputUnion(ki=_KeybdInput(code, 0, 0x2 if up else 0, 0, 0)))

        def _scan(self, name: str, up: bool):
            code = SCANCODES[name]
            flags = self.SCANCODE | (self.KEYUP if up else 0) | (self.EXTENDED if code > 0xFF else 0)
            return _Input(1, _InputUnion(ki=_KeybdInput(0, code & 0xFF, flags, 0, 0)))

        def _mouse(self, flags: int, dx: int = 0, dy: int = 0):
            return _Input(0, _InputUnion(mi=_MouseInput(dx, dy, 0, flags, 0, 0)))

        def keys(self, names: list[str], hold: float = 0.05) -> None:
            names = [key_name(n) for n in names]
            for name in names:
                self._send([self._scan(name, False)])
                time.sleep(0.03)
            time.sleep(hold)
            self._send([self._scan(name, True) for name in reversed(names)])

        def type_text(self, text: str) -> None:
            units = text.encode("utf-16-le")
            for i in range(0, len(units), 2):
                code = int.from_bytes(units[i:i + 2], "little")
                self._send([_Input(1, _InputUnion(ki=_KeybdInput(0, code, self.UNICODE, 0, 0))),
                            _Input(1, _InputUnion(ki=_KeybdInput(0, code, self.UNICODE | self.KEYUP, 0, 0)))])
                time.sleep(0.008)

        def hover(self, x: int, y: int) -> None:
            self.user32.SetCursorPos(x, y)
            time.sleep(0.05)
            self._send([self._mouse(self.MOVE, 1, 0), self._mouse(self.MOVE, -1, 0)])
            time.sleep(0.05)

        def click(self, x: int, y: int, right: bool = False, shift: bool = False) -> None:
            self.hover(x, y)
            if shift:
                self._send([self._scan("shift", False)])
                time.sleep(0.03)
            down, up = (self.RIGHTDOWN, self.RIGHTUP) if right else (self.LEFTDOWN, self.LEFTUP)
            self._send([self._mouse(down)])
            time.sleep(0.05)
            self._send([self._mouse(up)])
            if shift:
                time.sleep(0.03)
                self._send([self._scan("shift", True)])

        def move_relative(self, dx: int, dy: int) -> None:
            steps = max(1, max(abs(dx), abs(dy)) // 40)
            sent_x = sent_y = 0
            for i in range(1, steps + 1):
                nx, ny = dx * i // steps, dy * i // steps
                self._send([self._mouse(self.MOVE, nx - sent_x, ny - sent_y)])
                sent_x, sent_y = nx, ny
                time.sleep(0.01)

        def capture(self, window: Window) -> Frame:
            frame = self._grab(window, from_screen=False)
            if frame.is_blank():
                self.focus(window)
                frame = self._grab(window, from_screen=True)
            return frame

        def _grab(self, window: Window, from_screen: bool) -> Frame:
            x, y, w, h = self.client_rect(window)
            if w <= 0 or h <= 0:
                raise CliError("game window has no visible area (minimized?)")
            u, g = self.user32, self.gdi32
            screen = u.GetDC(None)
            memory = g.CreateCompatibleDC(screen)
            bitmap = g.CreateCompatibleBitmap(screen, w, h)
            old = g.SelectObject(memory, bitmap)
            try:
                if from_screen:
                    g.BitBlt(memory, 0, 0, w, h, screen, x, y, 0x00CC0020 | 0x40000000)
                else:
                    u.PrintWindow(window.handle, memory, 3)
                header = _BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
                buffer = ctypes.create_string_buffer(w * h * 4)
                g.GetDIBits(memory, bitmap, 0, h, buffer, ctypes.byref(header), 0)
            finally:
                g.SelectObject(memory, old)
                g.DeleteObject(bitmap)
                g.DeleteDC(memory)
                u.ReleaseDC(None, screen)
            bgra = buffer.raw
            rgb = bytearray(w * h * 3)
            rgb[0::3], rgb[1::3], rgb[2::3] = bgra[2::4], bgra[1::4], bgra[0::4]
            return Frame(w, h, bytes(rgb))

        def close(self, window: Window) -> None:
            self.user32.PostMessageW(window.handle, 0x0010, 0, 0)


class XDesktop(Desktop):
    def __init__(self):
        self.xdotool = which("xdotool")
        if not self.xdotool or not os.environ.get("DISPLAY"):
            raise CliError("controlling the game on Linux needs an X11 session (or XWayland) with xdotool installed")

    def _run(self, *args: str) -> str:
        proc = subprocess.run([self.xdotool, *args], capture_output=True, text=True)
        return proc.stdout

    def game_windows(self) -> list[Window]:
        found = []
        for wid in self._run("search", "--onlyvisible", "--name", "^Minecraft").split():
            pid = self._run("getwindowpid", wid).strip()
            found.append(Window(int(wid), int(pid or 0), self._run("getwindowname", wid).strip()))
        return found

    def client_rect(self, window: Window) -> tuple[int, int, int, int]:
        values = dict(line.split("=", 1) for line in self._run("getwindowgeometry", "--shell", str(window.handle)).split())
        if "WIDTH" not in values:
            raise CliError("game window is gone")
        return int(values["X"]), int(values["Y"]), int(values["WIDTH"]), int(values["HEIGHT"])

    def focus(self, window: Window) -> None:
        self._run("windowactivate", "--sync", str(window.handle))
        time.sleep(0.15)

    def keys(self, names: list[str], hold: float = 0.05) -> None:
        mapped = [XDOTOOL_NAMES.get(key_name(n), n) for n in names]
        for name in mapped:
            self._run("keydown", name)
        time.sleep(hold)
        for name in reversed(mapped):
            self._run("keyup", name)

    def type_text(self, text: str) -> None:
        self._run("type", "--delay", "15", "--", text)

    def hover(self, x: int, y: int) -> None:
        self._run("mousemove", str(x), str(y))
        time.sleep(0.05)

    def click(self, x: int, y: int, right: bool = False, shift: bool = False) -> None:
        self.hover(x, y)
        if shift:
            self._run("keydown", "Shift_L")
        self._run("click", "3" if right else "1")
        if shift:
            self._run("keyup", "Shift_L")

    def move_relative(self, dx: int, dy: int) -> None:
        self._run("mousemove_relative", "--", str(dx), str(dy))

    def capture(self, window: Window) -> Frame:
        convert = which("import")
        if not convert:
            raise CliError("screenshots on Linux need ImageMagick (`import`)")
        _, _, w, h = self.client_rect(window)
        proc = subprocess.run([convert, "-window", str(window.handle), "-depth", "8", "rgb:-"], capture_output=True)
        if proc.returncode or len(proc.stdout) < w * h * 3:
            raise CliError("screenshot failed: " + proc.stderr.decode(errors="replace")[-300:])
        return Frame(w, h, proc.stdout[: w * h * 3])

    def close(self, window: Window) -> None:
        self._run("windowclose", str(window.handle))


def desktop() -> Desktop:
    if os.name == "nt":
        return WindowsDesktop()
    if sys.platform.startswith("linux"):
        return XDesktop()
    raise CliError("controlling the game client is supported on Windows and Linux/X11; on this OS use test bots")
