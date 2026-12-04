"""Token extraction and JWT inspection for cookie-based sessions."""

from __future__ import annotations

import base64
import json
import unittest

from cine.auth import _extract_token, jwt_info


def make_jwt(payload: dict) -> str:
    def enc(obj) -> str:
        raw = json.dumps(obj).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{enc({'alg': 'none'})}.{enc(payload)}.sig"


class TestExtractToken(unittest.TestCase):
    def test_top_level_access_token(self):
        self.assertEqual(_extract_token({"accessToken": "abc.def.ghi"}), "abc.def.ghi")

    def test_nested_token(self):
        data = {"data": {"session": {"token": "x.y.z"}}}
        self.assertEqual(_extract_token(data), "x.y.z")

    def test_plain_jwt_string(self):
        token = make_jwt({"sub": "1"})
        self.assertEqual(_extract_token(token), token)

    def test_ignores_short_strings_under_unknown_keys(self):
        self.assertIsNone(_extract_token({"blob": "nope"}))


class TestJwtInfo(unittest.TestCase):
    def test_decodes_claims(self):
        token = make_jwt({"sub": "user-1", "email": "a@b.c", "exp": 1000})
        info = jwt_info(token)
        self.assertEqual(info["email"], "a@b.c")
        self.assertEqual(info["exp"], 1000)

    def test_bad_token_is_empty(self):
        self.assertEqual(jwt_info("garbage"), {})


if __name__ == "__main__":
    unittest.main()
