"""Tiny Telegram Bot API client: send messages, read commands, no framework.

The bot token is a secret.  Errors deliberately mention only the API method,
never the request URL, so a failed call cannot leak the token into a log.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import requests

API = "https://api.telegram.org"


class TelegramError(RuntimeError):
    """Telegram refused a call, was unreachable, or sent an invalid response."""


def chunks(text: str, size: int = 4000) -> list[str]:
    """Split text into Telegram-sized pieces (the API limit is 4096)."""
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


def is_ok(update: dict, chat_id: str) -> bool:
    """True when an update is ``/ok`` from the configured chat."""
    return is_command(update, chat_id, {"/ok", "ok"}) is not None


def is_command(update: dict, chat_id: str, commands: set[str]) -> str | None:
    """Return the command token when the update is one of ``commands``."""
    message = update.get("message") or update.get("edited_message") or {}
    chat = message.get("chat") or {}
    if str(chat.get("id")) != str(chat_id):
        return None
    text = (message.get("text") or "").strip().lower()
    if not text:
        return None
    command = text.split()[0].split("@", 1)[0]
    return command if command in commands else None


@dataclass
class TelegramBot:
    token: str
    chat_id: str
    timeout: float = 20.0
    _offset: int = 0
    _session: requests.Session = field(
        default_factory=requests.Session, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        self.token = (self.token or "").strip()
        self.chat_id = str(self.chat_id or "").strip()
        if not self.token or not self.chat_id:
            raise ValueError("Telegram token and chat id are both required")
        self._session.headers.update({"User-Agent": "cine-doom/1.0"})

    def _url(self, method: str) -> str:
        return f"{API}/bot{self.token}/{method}"

    def _call(self, method: str, payload: dict | None = None, timeout: float | None = None):
        try:
            resp = self._session.post(
                self._url(method),
                json=payload or {},
                timeout=timeout or self.timeout,
            )
        except requests.RequestException as exc:
            raise TelegramError(
                f"{method}: network error ({exc.__class__.__name__})"
            ) from None

        try:
            data = resp.json()
        except ValueError:
            raise TelegramError(f"{method}: HTTP {resp.status_code}") from None
        if not resp.ok or not data.get("ok"):
            description = data.get("description") or f"HTTP {resp.status_code}"
            raise TelegramError(f"{method}: {description}")
        return data.get("result")

    def me(self) -> dict:
        return self._call("getMe") or {}

    def send(self, text: str) -> None:
        for chunk in chunks(text):
            self._call(
                "sendMessage",
                {
                    "chat_id": self.chat_id,
                    "text": chunk,
                    "disable_web_page_preview": False,
                },
            )

    def updates(self, timeout: int = 0) -> list[dict]:
        result = self._call(
            "getUpdates",
            {
                "offset": self._offset,
                "timeout": max(0, int(timeout)),
                "allowed_updates": ["message"],
            },
            timeout=max(0, int(timeout)) + self.timeout,
        )
        updates = result or []
        for update in updates:
            uid = update.get("update_id")
            if isinstance(uid, int):
                self._offset = max(self._offset, uid + 1)
        return updates

    def drain(self) -> None:
        """Discard commands that arrived before this watch session started."""
        for _ in range(5):
            if not self.updates(timeout=0):
                return

    def wait_for_ok(self, timeout: float) -> bool:
        """Block up to ``timeout`` seconds waiting for /ok from the chat."""
        return self.wait_for(timeout, {"/ok", "ok"}) in {"/ok", "ok"}

    def wait_for(self, timeout: float, commands: set[str]) -> str | None:
        """Block up to ``timeout`` seconds waiting for one of ``commands``."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            poll = max(0, min(5, int(remaining)))
            for update in self.updates(timeout=poll):
                command = is_command(update, self.chat_id, commands)
                if command is not None:
                    return command
            if poll == 0:
                time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
