"""Telegram allowlist: id normalisation and persistence, no network."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cine.tgusers import UserStore, normalize_id


class TestNormalizeId(unittest.TestCase):
    def test_plain_and_prefixed_ids(self):
        self.assertEqual(normalize_id(6461979430), "6461979430")
        self.assertEqual(normalize_id(" 6461979430 "), "6461979430")
        self.assertEqual(normalize_id("id:6461979430"), "6461979430")
        self.assertEqual(normalize_id("-1001234"), "-1001234")

    def test_non_ids_are_rejected(self):
        for value in ("", None, "@someone", "12 34", "abc"):
            self.assertEqual(normalize_id(value), "")


class TestUserStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "tg_users.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_owner_is_always_allowed_but_not_listed(self):
        store = UserStore(self.path, owner="1")
        self.assertTrue(store.is_owner("1"))
        self.assertTrue(store.allows("1"))
        self.assertEqual(store.users(), [])
        self.assertFalse(store.add("1"))

    def test_add_remove_and_persistence(self):
        store = UserStore(self.path, owner="1")
        self.assertTrue(store.add("2"))
        self.assertFalse(store.add("2"))
        self.assertFalse(store.add("nope"))
        self.assertTrue(store.allows("2"))
        self.assertIn("2", store.users())

        reloaded = UserStore(self.path, owner="1")
        self.assertEqual(reloaded.users(), ["2"])
        self.assertTrue(reloaded.allows("2"))

        self.assertTrue(reloaded.remove("2"))
        self.assertFalse(reloaded.remove("2"))
        self.assertFalse(UserStore(self.path, owner="1").allows("2"))

    def test_owner_change_removes_stale_owner_from_the_list(self):
        self.path.write_text(json.dumps({"users": ["1", "2"]}))
        store = UserStore(self.path, owner="2")
        self.assertEqual(store.users(), ["1"])

    def test_corrupt_file_is_treated_as_empty(self):
        self.path.write_text("{not json")
        store = UserStore(self.path, owner="1")
        self.assertEqual(store.users(), [])

    def test_plain_list_is_accepted(self):
        self.path.write_text(json.dumps(["2", "3"]))
        store = UserStore(self.path, owner="1")
        self.assertEqual(store.users(), ["2", "3"])

    def test_file_is_private(self):
        store = UserStore(self.path, owner="1")
        store.add("2")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
