"""The .env writer used by ``doom.py --setup``."""

from __future__ import annotations

import stat
import tempfile
import unittest
from pathlib import Path

from cine.envfile import read_env, remove_keys, set_values


class TestEnvFile(unittest.TestCase):
    def test_updates_in_place_and_preserves_unrelated_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "# keep this comment\n"
                "CINE_EMAIL=me@example.com\n"
                "DOOM_MOVIE=Old title\n"
            )

            set_values(
                path,
                {
                    "DOOM_MOVIE": "Doomsday",
                    "DOOM_TG_TOKEN": "123:secret",
                    "DOOM_VENUE": "Centrepoint, Uttara",
                },
            )

            text = path.read_text()
            self.assertIn("# keep this comment", text)
            self.assertIn("CINE_EMAIL=me@example.com", text)
            self.assertIn("DOOM_MOVIE=Doomsday", text)
            self.assertIn("DOOM_TG_TOKEN=123:secret", text)
            self.assertIn("DOOM_VENUE='Centrepoint, Uttara'", text)
            self.assertEqual(text.count("DOOM_MOVIE="), 1)

            parsed = read_env(path)
            self.assertEqual(parsed["DOOM_MOVIE"], "Doomsday")
            self.assertEqual(parsed["DOOM_VENUE"], "Centrepoint, Uttara")
            self.assertEqual(parsed["DOOM_TG_TOKEN"], "123:secret")

    def test_file_becomes_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("DOOM_MOVIE=Doomsday\n")
            set_values(path, {"DOOM_QUANTITY": "2"})
            mode = stat.S_IMODE(path.stat().st_mode)
            self.assertEqual(mode, 0o600)

    def test_remove_keys_drops_only_the_listed_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "# keep\n"
                "DOOM_MOVIE=Old title\n"
                "export DOOM_VENUE='Old venue'\n"
                "DOOM_VENUE_ID=v1\n"
                "DOOM_HALL_ID=h1\n"
            )
            remove_keys(path, ["DOOM_MOVIE", "DOOM_VENUE"])
            parsed = read_env(path)
            self.assertEqual(parsed, {"DOOM_VENUE_ID": "v1", "DOOM_HALL_ID": "h1"})
            self.assertTrue(path.read_text().startswith("# keep"))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
