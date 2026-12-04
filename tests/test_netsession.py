"""CSRF token extraction, which every form-based login needs."""

from __future__ import annotations

import unittest

from cine.netsession import find_csrf


class TestFindCsrf(unittest.TestCase):
    def test_hidden_input_name_first(self):
        html = '<input name="csrf_token" value="abc123">'
        self.assertEqual(find_csrf(html), "abc123")

    def test_hidden_input_value_first(self):
        html = "<input value='xyz789' name='_csrf_token'>"
        self.assertEqual(find_csrf(html), "xyz789")

    def test_meta_tag(self):
        html = '<meta name="csrf-token" content="meta-token">'
        self.assertEqual(find_csrf(html), "meta-token")

    def test_inline_json(self):
        html = 'window.__DATA__ = {"csrfToken": "json-token"};'
        self.assertEqual(find_csrf(html), "json-token")

    def test_missing(self):
        self.assertIsNone(find_csrf("<html><body>nothing here</body></html>"))


if __name__ == "__main__":
    unittest.main()
