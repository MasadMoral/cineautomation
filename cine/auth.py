"""Account login over plain HTTP.

Fill in ``FormLogin`` for a real site, or write your own object with the same
``login(session, credentials)`` method. Credentials come from the environment,
never from a config file in the repo.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Protocol

from .netsession import HttpSession, find_csrf


@dataclass
class Credentials:
    email: str
    password: str

    @classmethod
    def from_env(cls, prefix: str = "CINE") -> "Credentials":
        email = os.environ.get(f"{prefix}_EMAIL", "").strip()
        password = os.environ.get(f"{prefix}_PASSWORD", "")
        if not email or not password:
            raise SystemExit(
                f"set {prefix}_EMAIL and {prefix}_PASSWORD in the environment"
            )
        return cls(email=email, password=password)

    def __repr__(self) -> str:  # never leak the password into logs
        return f"Credentials(email={self.email!r}, password=***)"


class Login(Protocol):
    def login(self, session: HttpSession, credentials: Credentials) -> None: ...


@dataclass
class FormLogin:
    """Usual email+password form with a hidden CSRF field."""

    path: str = "/login"
    email_field: str = "email"
    password_field: str = "password"
    csrf_field: str = "csrf_token"
    success_check: Callable[[dict], bool] | None = None

    def login(self, session: HttpSession, credentials: Credentials) -> None:
        page = session.request("GET", self.path)
        token = find_csrf(page.text)

        payload = {
            self.email_field: credentials.email,
            self.password_field: credentials.password,
        }
        if token:
            payload[self.csrf_field] = token

        resp = session.request(
            "POST",
            self.path,
            data=payload,
            headers={
                "Referer": session.url(self.path),
                "Origin": session.base,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )

        try:
            body = resp.json()
        except ValueError:
            body = {}

        if self.success_check is not None:
            if not self.success_check(body):
                raise RuntimeError(f"login rejected: {resp.status_code} {body or resp.text[:200]}")
        elif resp.status_code >= 400 or "invalid" in resp.text.lower():
            raise RuntimeError(f"login failed: {resp.status_code} {resp.text[:200]}")

        session.save_cookies()


class SessionExpired(RuntimeError):
    """The imported browser session is gone and must be re-exported."""


def default_cookie_path() -> Path:
    override = os.environ.get("CINE_COOKIE_FILE")
    if override:
        return Path(override).expanduser()
    local = Path.cwd() / "cookies.txt"
    if local.exists():
        return local
    return Path.home() / ".config" / "cine" / "star-cookies.txt"


TOKEN_KEYS = ("accessToken", "access_token", "token", "jwt", "idToken")


def _looks_like_jwt(value: str) -> bool:
    return value.count(".") == 2 and len(value) > 40


def _extract_token(payload) -> str | None:
    if isinstance(payload, str):
        return payload if _looks_like_jwt(payload) else None
    if isinstance(payload, dict):
        for key in TOKEN_KEYS:
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
        for value in payload.values():
            found = _extract_token(value)
            if found:
                return found
    if isinstance(payload, list):
        for value in payload:
            found = _extract_token(value)
            if found:
                return found
    return None


def jwt_info(token: str) -> dict:
    """Decode a JWT payload without verifying it, for display only."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, IndexError, json.JSONDecodeError):
        return {}


@dataclass
class CookieAuth:
    """Reuse a session you created by logging in normally, once.

    No password, no Turnstile, no browser at run time: the script loads the
    cookies your browser exported, exchanges them for an API token, and keeps
    that token warm through the site's own refresh endpoint.
    """

    cookie_path: Path = field(default_factory=default_cookie_path)
    web_base: str = "https://starcineplex.com"
    _session: HttpSession | None = field(default=None, repr=False, compare=False)
    _token: str | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.cookie_path = Path(self.cookie_path).expanduser()
        self._session = HttpSession(self.web_base, cookie_path=self.cookie_path)

    @property
    def session(self) -> HttpSession:
        assert self._session is not None
        return self._session

    def _token_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Origin": self.web_base,
            "Referer": f"{self.web_base}/",
        }

    def refresh(self) -> bool:
        resp = self.session.request(
            "POST", "/api/auth/refresh", headers=self._token_headers()
        )
        if resp.ok:
            self.session.save_cookies()
            self._token = None
            return True
        return False

    def token(self, force: bool = False) -> str:
        if self._token and not force:
            return self._token
        if not self.cookie_path.exists():
            raise SessionExpired(
                f"no cookie file at {self.cookie_path}\n"
                "paste a Netscape cookies.txt export into that file "
                "(or set CINE_COOKIE_FILE)."
            )

        if not self.session.s.cookies:
            raise SessionExpired(
                f"{self.cookie_path} has no cookies in it yet - "
                "open it and paste your browser's cookies.txt export below the comments."
            )

        resp = self.session.request("GET", "/api/auth/token", headers=self._token_headers())
        if resp.status_code in (401, 403):
            if not self.refresh():
                raise SessionExpired(
                    "session expired and refresh failed - log in again and re-export cookies"
                )
            resp = self.session.request(
                "GET", "/api/auth/token", headers=self._token_headers()
            )
        if resp.status_code in (401, 403):
            raise SessionExpired(
                "session expired - log in again and re-export cookies"
            )
        resp.raise_for_status()

        token = _extract_token(resp.json())
        if not token:
            raise SessionExpired(
                "the token endpoint answered but without a usable token"
            )
        self._token = token
        return token

    def check(self) -> dict:
        token = self.token()
        info = jwt_info(token)
        exp = info.get("exp")
        return {
            "ok": True,
            "subject": info.get("sub") or info.get("name") or info.get("preferred_username"),
            "email": info.get("email"),
            "expires_at": datetime.fromtimestamp(exp, tz=timezone.utc) if exp else None,
            "cookie_file": str(self.cookie_path),
        }
