#!/usr/bin/env python3
"""Strip cookies, tokens and PII from a HAR so it can be shared safely.

Usage:
    python3 tools/sanitize_har.py capture.har -o capture.sanitized.har

Keeps structure (URLs, methods, header *names*, bodies, status codes) and
replaces values that matter for privacy: Cookie/Set-Cookie/Authorization,
JWTs, emails, card-length digit strings, and token-ish query/body fields.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

MARK = "<redacted>"

SENSITIVE_HEADERS = {
    "cookie",
    "set-cookie",
    "authorization",
    "proxy-authorization",
    "x-api-key",
    "x-console-signature",
    "x-console-nonce",
    "x-console-id",
    "x-print-token",
    "x-signalr-connection-token",
    "x-sensitive-confirm",
}

SENSITIVE_FIELD = re.compile(
    r"(token|secret|password|passwd|authorization|session|otp|pin|card|cvv|"
    r"email|phone|msisdn|qr|signature|nonce|api[_-]?key)",
    re.IGNORECASE,
)

JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
CARD_RE = re.compile(r"\b\d{13,19}\b")


def clean_string(value: str) -> str:
    value = JWT_RE.sub("<redacted-jwt>", value)
    value = EMAIL_RE.sub("<redacted-email>", value)
    value = CARD_RE.sub("<redacted-number>", value)
    return value


def redact_json(value, key: str = ""):
    if isinstance(value, dict):
        return {k: redact_json(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_json(v, key) for v in value]
    if isinstance(value, str):
        if key and SENSITIVE_FIELD.search(key):
            return MARK
        return clean_string(value)
    if isinstance(value, (int, float)) and key and SENSITIVE_FIELD.search(key):
        return MARK
    return value


def sanitize_url(url: str) -> str:
    parts = urlsplit(url)
    query = [
        (k, MARK if SENSITIVE_FIELD.search(k) else clean_string(v))
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
    ]
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


def sanitize_body(post_data: dict) -> None:
    text = post_data.get("text")
    if text:
        stripped = text.strip()
        if stripped.startswith(("{", "[")):
            try:
                post_data["text"] = json.dumps(redact_json(json.loads(stripped)))
            except json.JSONDecodeError:
                post_data["text"] = clean_string(text)
        elif "=" in stripped:
            pairs = parse_qsl(stripped, keep_blank_values=True)
            post_data["text"] = urlencode(
                [
                    (k, MARK if SENSITIVE_FIELD.search(k) else clean_string(v))
                    for k, v in pairs
                ]
            )
        else:
            post_data["text"] = clean_string(text)

    for param in post_data.get("params", []) or []:
        name = param.get("name", "")
        if SENSITIVE_FIELD.search(name):
            param["value"] = MARK
        else:
            param["value"] = clean_string(param.get("value", ""))


def sanitize_content(content: dict) -> None:
    if not content:
        return
    if content.get("encoding") == "base64":
        content.pop("text", None)
        content["text"] = "<binary omitted>"
        return
    text = content.get("text")
    if not text:
        return
    try:
        content["text"] = json.dumps(redact_json(json.loads(text)))
    except json.JSONDecodeError:
        content["text"] = clean_string(text)


def sanitize_har(har: dict) -> dict:
    for entry in har.get("log", {}).get("entries", []):
        request = entry.get("request", {})
        response = entry.get("response", {})

        request["url"] = sanitize_url(request.get("url", ""))
        for header in request.get("headers", []) or []:
            if header.get("name", "").lower() in SENSITIVE_HEADERS:
                header["value"] = MARK
            else:
                header["value"] = clean_string(header.get("value", ""))
        for cookie in request.get("cookies", []) or []:
            cookie["value"] = MARK
        for param in request.get("queryString", []) or []:
            if SENSITIVE_FIELD.search(param.get("name", "")):
                param["value"] = MARK
            else:
                param["value"] = clean_string(param.get("value", ""))

        if request.get("postData"):
            sanitize_body(request["postData"])

        for header in response.get("headers", []) or []:
            if header.get("name", "").lower() in SENSITIVE_HEADERS:
                header["value"] = MARK
            else:
                header["value"] = clean_string(header.get("value", ""))
        for cookie in response.get("cookies", []) or []:
            cookie["value"] = MARK
        if response.get("content"):
            sanitize_content(response["content"])

        location = response.get("redirectURL")
        if location:
            response["redirectURL"] = sanitize_url(location)
    return har


def summarise(har: dict, limit: int = 40) -> list[str]:
    lines = []
    for entry in har.get("log", {}).get("entries", []):
        request = entry.get("request", {})
        response = entry.get("response", {})
        if request.get("method") not in {"POST", "PUT", "PATCH"}:
            continue
        lines.append(
            f"{response.get('status', '?')} {request.get('method')} "
            f"{sanitize_url(request.get('url', ''))}"
        )
    return lines[:limit]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("har", type=Path, help="HAR file to sanitize")
    parser.add_argument("-o", "--output", type=Path, help="output path")
    parser.add_argument("--quiet", action="store_true", help="no summary")
    args = parser.parse_args(argv)

    data = json.loads(args.har.read_text())
    clean = sanitize_har(data)

    output = args.output or args.har.with_suffix(".sanitized.har")
    text = json.dumps(clean, indent=2, ensure_ascii=False)
    output.write_text(text)
    output.chmod(0o600)

    if not args.quiet:
        posts = summarise(clean)
        print(f"wrote {output} ({len(posts)} write requests kept)")
        for line in posts:
            print("  " + line)
        leftovers = JWT_RE.findall(text) or EMAIL_RE.findall(text)
        if leftovers:
            print(
                f"warning: {len(leftovers)} token/email-looking strings remain; "
                "check the output before sharing",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
