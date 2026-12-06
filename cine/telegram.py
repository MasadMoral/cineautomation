"""Tiny Telegram Bot API client: send messages, read commands, no framework.

The bot token is a secret.  Errors deliberately mention only the API method,
never the request URL, so a failed call cannot leak the token into a log.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests

API = "https://api.telegram.org"


class TelegramError(RuntimeError):
    """Telegram refused a call, was unreachable, or sent an invalid response."""


def chunks(text: str, size: int = 4000) -> list[str]:
    """Split text into Telegram-sized pieces (the API limit is 4096)."""
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


@dataclass
class Message:
    """One text message from Telegram, already tokenised."""

    command: str
    args: list[str]
    text: str
    chat_id: str
    user_id: str
    username: str = ""


def parse_message(update: dict) -> Message | None:
    """Turn a raw ``getUpdates`` entry into a :class:`Message`."""
    if not isinstance(update, dict):
        return None
    message = update.get("message") or update.get("edited_message") or {}
    text = (message.get("text") or "").strip()
    if not text:
        return None
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    parts = text.split()
    return Message(
        command=parts[0].split("@", 1)[0].lower(),
        args=parts[1:],
        text=text,
        chat_id=str(chat.get("id") or ""),
        user_id=str(sender.get("id") or chat.get("id") or ""),
        username=str(sender.get("username") or ""),
    )


def is_ok(update: dict, chat_id: str) -> bool:
    """True when an update is ``/ok`` from the configured chat."""
    return is_command(update, chat_id, {"/ok", "ok"}) is not None


def is_command(update: dict, chat_id: str, commands: set[str]) -> str | None:
    """Return the command token when the update is one of ``commands``."""
    message = parse_message(update)
    if message is None or str(message.chat_id) != str(chat_id):
        return None
    return message.command if message.command in commands else None


@dataclass
class TelegramBot:
    token: str
    chat_id: str
    timeout: float = 20.0
    offset_path: Path | None = None
    _offset: int = 0
    _pending: list[Message] = field(default_factory=list)
    _session: requests.Session = field(
        default_factory=requests.Session, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        self.token = (self.token or "").strip()
        self.chat_id = str(self.chat_id or "").strip()
        if not self.token or not self.chat_id:
            raise ValueError("Telegram token and chat id are both required")
        self._session.headers.update({"User-Agent": "cine-doom/1.0"})
        self._load_offset()

    # -- offset persistence ---------------------------------------------
    def _load_offset(self) -> None:
        if self.offset_path is None:
            return
        try:
            raw = Path(self.offset_path).read_text().strip()
            self._offset = int(raw or 0)
        except (OSError, ValueError):
            self._offset = 0

    def save_offset(self) -> None:
        """Remember the last consumed update so a reboot is not a loop."""
        if self.offset_path is None:
            return
        path = Path(self.offset_path)
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(str(self._offset))
            os.chmod(tmp, 0o600)
            tmp.replace(path)
        except OSError:
            return

    # -- transport -------------------------------------------------------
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

    def send(self, text: str, chat_id: str | None = None) -> None:
        target = str(chat_id or self.chat_id)
        for chunk in chunks(text):
            self._call(
                "sendMessage",
                {
                    "chat_id": target,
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
        if updates:
            self.save_offset()
        return updates

    def drain(self) -> None:
        """Discard commands that arrived before this watch session started."""
        for _ in range(5):
            if not self.updates(timeout=0):
                return

    def next_message(self, timeout: float = 0.0) -> Message | None:
        """Return the next text message, from any chat, or ``None``."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if self._pending:
                return self._pending.pop(0)
            remaining = deadline - time.monotonic()
            poll = max(0, min(5, int(remaining)))
            parsed = [
                item
                for item in (parse_message(u) for u in self.updates(timeout=poll))
                if item is not None
            ]
            self._pending.extend(parsed)
            if self._pending:
                return self._pending.pop(0)
            if time.monotonic() >= deadline:
                return None
            if poll == 0:
                time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))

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
            message = self.next_message(remaining)
            if message is None:
                return None
            if (
                str(message.chat_id) == str(self.chat_id)
                and message.command in commands
            ):
                return message.command
