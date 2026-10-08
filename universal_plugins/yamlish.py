"""Minimal YAML subset reader for plugin descriptors (block maps, lists, flow lists, scalars)."""

from __future__ import annotations

import re

_KEY = re.compile(r"""^(?P<key>"[^"]*"|'[^']*'|[^:#'"][^:]*?)\s*:(?:\s+(?P<rest>.*)|$)""")


def parse(text: str):
    lines = []
    for raw in text.splitlines():
        line = _strip_comment(raw).rstrip()
        if line.strip() and not line.strip().startswith(("---", "...")):
            lines.append((len(line) - len(line.lstrip(" ")), line.strip()))
    if not lines:
        return {}
    value, _ = _block(lines, 0, lines[0][0])
    return value


def _strip_comment(line: str) -> str:
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def _block(lines, i, indent):
    if lines[i][1].startswith("-"):
        return _list(lines, i, indent)
    result = {}
    while i < len(lines) and lines[i][0] == indent and not lines[i][1].startswith("- "):
        match = _KEY.match(lines[i][1])
        i += 1
        if not match:
            continue
        key = match.group("key").strip("'\"")
        rest = (match.group("rest") or "").strip()
        if rest[:1] in ("|", ">"):
            buf = []
            while i < len(lines) and lines[i][0] > indent:
                buf.append(lines[i][1])
                i += 1
            result[key] = ("\n" if rest[0] == "|" else " ").join(buf)
        elif rest:
            result[key] = scalar(rest)
        elif i < len(lines) and (lines[i][0] > indent or (lines[i][0] == indent and lines[i][1].startswith("-"))):
            result[key], i = _block(lines, i, lines[i][0])
        else:
            result[key] = None
    return result, i


def _list(lines, i, indent):
    items = []
    while i < len(lines) and lines[i][0] == indent and lines[i][1].startswith("-"):
        rest = lines[i][1][1:].strip()
        i += 1
        if not rest:
            if i < len(lines) and lines[i][0] > indent:
                value, i = _block(lines, i, lines[i][0])
                items.append(value)
            else:
                items.append(None)
        elif _KEY.match(rest) and not rest.startswith(("'", '"')):
            sub = [(indent + 2, rest)]
            while i < len(lines) and lines[i][0] > indent:
                sub.append(lines[i])
                i += 1
            items.append(_block(sub, 0, indent + 2)[0])
        else:
            items.append(scalar(rest))
    return items, i


def scalar(text: str):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [scalar(part) for part in _split_flow(inner)] if inner else []
    if text == "{}":
        return {}
    if text.lower() in ("true", "yes", "on"):
        return True
    if text.lower() in ("false", "no", "off"):
        return False
    if text.lower() in ("null", "~"):
        return None
    return text


def _split_flow(text: str) -> list[str]:
    parts, buf, quote = [], "", None
    for ch in text:
        if quote:
            quote = None if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == ",":
            parts.append(buf)
            buf = ""
            continue
        buf += ch
    parts.append(buf)
    return [p.strip() for p in parts if p.strip()]
