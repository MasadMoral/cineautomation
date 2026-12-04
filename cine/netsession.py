"""Plain-HTTP session: cookies, CSRF, retries. No browser, no GUI."""

from __future__ import annotations

import http.cookiejar
import os
import re
import time
from pathlib import Path

import requests

DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

CSRF_PATTERNS = (
    r'name=["\']_?csrf[_-]?token["\'][^>]*value=["\']([^"\']+)',
    r'value=["\']([^"\']+)["\'][^>]*name=["\']_?csrf[_-]?token["\']',
    r'<meta[^>]+name=["\']_?csrf[_-]?token["\'][^>]+content=["\']([^"\']+)',
    r'"_?csrf[_-]?token"\s*:\s*"([^"]+)"',
    r'"csrfToken"\s*:\s*"([^"]+)"',
    r'name=["\']_token["\'][^>]*value=["\']([^"\']+)',
)


def find_csrf(text: str) -> str | None:
    """Pull a CSRF token out of HTML or an inline bootstrap JSON blob."""
    for pattern in CSRF_PATTERNS:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


class HttpSession:
    """A requests session with the bits every booking site needs.

    Cookies are the auth token, so they're written with 0600 permissions.
    """

    def __init__(
        self,
        base_url: str = "",
        headers: dict[str, str] | None = None,
        timeout: float = 20.0,
        retries: int = 3,
        cookie_path: str | Path | None = None,
    ) -> None:
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self.cookie_path = Path(cookie_path) if cookie_path else None
        self.s = requests.Session()
        self.s.headers.update(
            {
                "User-Agent": DEFAULT_UA,
                "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            }
        )
        if headers:
            self.s.headers.update(headers)
        if self.cookie_path and self.cookie_path.exists():
            self.load_cookies()

    def url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        return f"{self.base}/{path.lstrip('/')}"

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        data: dict | None = None,
        headers: dict[str, str] | None = None,
        allow_redirects: bool = True,
    ) -> requests.Response:
        last: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                resp = self.s.request(
                    method,
                    self.url(path),
                    json=json_body,
                    data=data,
                    headers=headers,
                    timeout=self.timeout,
                    allow_redirects=allow_redirects,
                )
                if resp.status_code >= 500 and attempt < self.retries:
                    time.sleep(0.4 * attempt)
                    continue
                return resp
            except requests.RequestException as exc:
                last = exc
                if attempt < self.retries:
                    time.sleep(0.4 * attempt)
        assert last is not None
        raise last

    def get_json(self, path: str, **kw) -> dict:
        resp = self.request("GET", path, **kw)
        resp.raise_for_status()
        return resp.json()

    def post_json(self, path: str, payload: dict, **kw) -> dict:
        resp = self.request("POST", path, json_body=payload, **kw)
        resp.raise_for_status()
        return resp.json()

    def save_cookies(self, path: str | Path | None = None) -> None:
        target = Path(path or self.cookie_path or "")
        if not target:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        jar_cls = getattr(self, "_jar_cls", http.cookiejar.LWPCookieJar)
        jar = jar_cls(str(target))
        for cookie in self.s.cookies:
            jar.set_cookie(cookie)
        jar.save(ignore_discard=True, ignore_expires=True)
        os.chmod(target, 0o600)

    def load_cookies(self, path: str | Path | None = None) -> bool:
        target = Path(path or self.cookie_path or "")
        if not target.exists():
            return False

        # Browser exports are Netscape format; our own files are LWP. Try the
        # likely one first, then fall back, and treat a header-only file as empty.
        text = target.read_text(errors="ignore")
        looks_netscape = "Netscape HTTP Cookie File" in text or any(
            "\t" in line
            for line in text.splitlines()
            if line.strip() and not line.startswith("#")
        )
        order = (
            [http.cookiejar.MozillaCookieJar, http.cookiejar.LWPCookieJar]
            if looks_netscape
            else [http.cookiejar.LWPCookieJar, http.cookiejar.MozillaCookieJar]
        )

        for jar_cls in order:
            try:
                jar = jar_cls(str(target))
                jar.load(ignore_discard=True, ignore_expires=True)
            except (OSError, http.cookiejar.LoadError):
                continue
            self._jar_cls = jar_cls
            for cookie in jar:
                self.s.cookies.set_cookie(cookie)
            return True
        return False
