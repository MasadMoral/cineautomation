"""Telegram helper: command parsing and message splitting, no network."""

from __future__ import annotations

import unittest

from cine.telegram import TelegramBot, chunks, is_command, is_ok


def update(text: str, chat_id: int = 12345) -> dict:
    return {"message": {"chat": {"id": chat_id}, "text": text}}


class TestCommands(unittest.TestCase):
    def test_ok_from_the_configured_chat(self):
        self.assertTrue(is_ok(update("/ok"), "12345"))
        self.assertTrue(is_ok(update("/ok@my_bot"), "12345"))
        self.assertTrue(is_ok(update("OK"), "12345"))

    def test_ok_from_another_chat_is_ignored(self):
        self.assertFalse(is_ok(update("/ok", chat_id=999), "12345"))

    def test_other_commands_are_ignored(self):
        self.assertFalse(is_ok(update("/start"), "12345"))
        self.assertFalse(is_ok(update("hello"), "12345"))
        self.assertFalse(is_ok({"message": {"chat": {"id": 12345}}}, "12345"))

    def test_status_command_is_recognized(self):
        self.assertEqual(
            is_command(update("/status"), "12345", {"/status", "status"}),
            "/status",
        )
        self.assertEqual(
            is_command(update("/STATUS@my_bot"), "12345", {"/status", "status"}),
            "/status",
        )
        self.assertEqual(
            is_command(update("/start"), "12345", {"/ok", "ok", "/status", "status"}),
            None,
        )
        self.assertEqual(
            is_command(update("/status", chat_id=999), "12345", {"/status", "status"}),
            None,
        )

    def test_force_command_is_recognized(self):
        commands = {"/ok", "ok", "/status", "status", "/released", "released", "/force", "force"}
        self.assertEqual(is_command(update("/force"), "12345", commands), "/force")
        self.assertEqual(is_command(update("/FORCE@my_bot"), "12345", commands), "/force")
        self.assertEqual(is_command(update("force"), "12345", commands), "force")
        self.assertEqual(
            is_command(update("/status"), "12345", commands), "/status"
        )
        self.assertEqual(
            is_command(update("/released"), "12345", commands), "/released"
        )


class TestChunks(unittest.TestCase):
    def test_long_messages_are_split_below_the_limit(self):
        parts = chunks("x" * 8001)
        self.assertEqual([len(part) for part in parts], [4000, 4000, 1])

    def test_empty_message_still_returns_one_part(self):
        self.assertEqual(chunks(""), [""])


class TestConfig(unittest.TestCase):
    def test_token_and_chat_are_required(self):
        with self.assertRaises(ValueError):
            TelegramBot("", "123")
        with self.assertRaises(ValueError):
            TelegramBot("123:abc", "")


if __name__ == "__main__":
    unittest.main()
