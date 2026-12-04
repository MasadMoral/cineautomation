"""The HAR sanitizer must remove secrets but keep request structure."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "sanitize_har.py"
spec = importlib.util.spec_from_file_location("sanitize_har", MODULE_PATH)
sanitize_har = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(sanitize_har)

SECRET = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.c2lnbmF0dXJlc2lnbmF0dXJl"


def sample_har() -> dict:
    return {
        "log": {
            "entries": [
                {
                    "request": {
                        "method": "POST",
                        "url": "https://api.kichole.com/inventory/api/shows/abc/lock-seats?orgId=0ab1&token=leak",
                        "headers": [
                            {"name": "Authorization", "value": f"Bearer {SECRET}"},
                            {"name": "Cookie", "value": "kc_session=leak"},
                            {"name": "Content-Type", "value": "application/json"},
                            {"name": "Next-Action", "value": "abc123"},
                        ],
                        "cookies": [{"name": "__Host-kc_session", "value": "leak"}],
                        "queryString": [
                            {"name": "orgId", "value": "0ab1"},
                            {"name": "token", "value": "leak"},
                        ],
                        "postData": {
                            "mimeType": "application/json",
                            "text": '{"seatIds":["D03"],"email":"a@b.c","turnstileToken":"leak"}',
                        },
                    },
                    "response": {
                        "status": 200,
                        "headers": [{"name": "Set-Cookie", "value": "kc_session=leak"}],
                        "content": {
                            "mimeType": "application/json",
                            "text": '{"ok":true,"accessToken":"%s","email":"a@b.c"}' % SECRET,
                        },
                    },
                }
            ]
        }
    }


class TestSanitizeHar(unittest.TestCase):
    def setUp(self):
        self.clean = sanitize_har.sanitize_har(sample_har())
        self.entry = self.clean["log"]["entries"][0]
        self.text = str(self.clean)

    def test_no_jwt_or_email_left(self):
        self.assertNotIn(SECRET, self.text)
        self.assertNotIn("a@b.c", self.text)

    def test_structure_survives(self):
        self.assertIn("/inventory/api/shows/abc/lock-seats", self.text)
        self.assertIn("Next-Action", self.text)
        self.assertIn("seatIds", self.text)

    def test_sensitive_headers_redacted(self):
        headers = {h["name"]: h["value"] for h in self.entry["request"]["headers"]}
        self.assertEqual(headers["Authorization"], "<redacted>")
        self.assertEqual(headers["Cookie"], "<redacted>")
        self.assertEqual(headers["Next-Action"], "abc123")

    def test_query_and_cookies_redacted(self):
        query = {q["name"]: q["value"] for q in self.entry["request"]["queryString"]}
        self.assertEqual(query["token"], "<redacted>")
        self.assertEqual(self.entry["request"]["cookies"][0]["value"], "<redacted>")

    def test_body_fields_redacted_but_seats_kept(self):
        body = self.entry["request"]["postData"]["text"]
        self.assertIn("D03", body)
        self.assertIn("<redacted>", body)
        self.assertNotIn("turnstileToken\": \"leak", body)


if __name__ == "__main__":
    unittest.main()
