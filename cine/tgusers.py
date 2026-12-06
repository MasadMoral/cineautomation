"""Authorised Telegram users, persisted next to the bot's other state.

The bot owner is always allowed; everyone else has to be added with ``/add``.
IDs are Telegram *user* ids (the same number ``/whoami`` reports), kept as
strings so large ids cannot lose precision.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

DEFAULT_USERS_FILE = Path("tg_users.json")
_ID_RE = re.compile(r"-?\d+")


def normalize_id(value: object) -> str:
    """Return a clean Telegram id, or ``""`` when ``value`` is not one."""
    text = str(value or "").strip()
    if text.startswith("id:"):
        text = text[3:].strip()
    return text if _ID_RE.fullmatch(text) else ""


class UserStore:
    """Allowlist of extra users, loaded from and saved to ``path``."""

    def __init__(self, path: str | Path = DEFAULT_USERS_FILE, owner: str = "") -> None:
        self.path = Path(path)
        self.owner = normalize_id(owner)
        self._users: list[str] = []
        self.load()

    # -- persistence -----------------------------------------------------
    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self._users = []
            return
        if isinstance(raw, dict):
            raw = raw.get("users") or []
        if not isinstance(raw, list):
            self._users = []
            return
        seen: list[str] = []
        for item in raw:
            user = normalize_id(item)
            if user and user != self.owner and user not in seen:
                seen.append(user)
        self._users = seen

    def save(self) -> None:
        data = json.dumps({"users": self._users}, indent=2) + "\n"
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(data)
            os.chmod(tmp, 0o600)
            tmp.replace(self.path)
        except OSError:
            return

    # -- queries ---------------------------------------------------------
    def __contains__(self, user: object) -> bool:
        return self.allows(user)

    def __len__(self) -> int:
        return len(self._users)

    def users(self) -> list[str]:
        return list(self._users)

    def allows(self, user: object) -> bool:
        candidate = normalize_id(user)
        if not candidate:
            return False
        return candidate == self.owner or candidate in self._users

    def is_owner(self, user: object) -> bool:
        candidate = normalize_id(user)
        return bool(candidate and candidate == self.owner)

    # -- mutations -------------------------------------------------------
    def add(self, user: object) -> bool:
        candidate = normalize_id(user)
        if not candidate or candidate == self.owner or candidate in self._users:
            return False
        self._users.append(candidate)
        self.save()
        return True

    def remove(self, user: object) -> bool:
        candidate = normalize_id(user)
        if candidate in self._users:
            self._users.remove(candidate)
            self.save()
            return True
        return False
