"""Read and update a .env file without disturbing unrelated keys."""

from __future__ import annotations

import os
import re
from pathlib import Path


def read_env(path: str | Path) -> dict[str, str]:
    """Parse KEY=VALUE lines, including ``export`` and simple quoting."""
    target = Path(path)
    out: dict[str, str] = {}
    if not target.exists():
        return out

    for raw in target.read_text(errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        out[key] = value
    return out


def _quote(value: str) -> str:
    text = str(value)
    if not text:
        return ""
    if any(char.isspace() for char in text) or "#" in text:
        if "'" not in text:
            return f"'{text}'"
        return '"' + text.replace('"', '\\"') + '"'
    return text


def set_values(path: str | Path, values: dict[str, str]) -> Path:
    """Replace known keys in place, append new ones, and keep 0600 permissions.

    Comments and unrelated keys are preserved.  No value is ever printed.
    """
    target = Path(path)
    lines = target.read_text(errors="ignore").splitlines() if target.exists() else []
    patterns = {
        key: re.compile(rf"^\s*(?:export\s+)?{re.escape(key)}\s*=")
        for key in values
    }
    written: set[str] = set()
    out: list[str] = []

    for line in lines:
        replaced = False
        for key, pattern in patterns.items():
            if pattern.match(line):
                out.append(f"{key}={_quote(values[key])}")
                written.add(key)
                replaced = True
                break
        if not replaced:
            out.append(line)

    missing = [key for key in values if key not in written]
    if missing:
        if out and out[-1].strip():
            out.append("")
        out.append("# --- Doomsday watcher ---")
        out.extend(f"{key}={_quote(values[key])}" for key in missing)

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(out).rstrip() + "\n")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


def remove_keys(path: str | Path, keys: list[str]) -> Path:
    """Delete ``KEY=...`` lines (and their ``export`` form) from a .env file."""
    target = Path(path)
    if not target.exists() or not keys:
        return target
    patterns = [
        re.compile(rf"^\s*(?:export\s+)?{re.escape(key)}\s*=") for key in keys
    ]
    lines = target.read_text(errors="ignore").splitlines()
    out = [
        line
        for line in lines
        if not any(pattern.match(line) for pattern in patterns)
    ]
    target.write_text("\n".join(out).rstrip() + "\n")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target
