"""Pure helpers from the terminal UI (no input required)."""

from __future__ import annotations

import unittest
from datetime import datetime

from cine.adapters.base import Showtime
from cine.tui import _seat_ids, _seat_key, _fmt_show


class TestSeatIds(unittest.TestCase):
    def test_natural_numeric_order(self):
        self.assertEqual(_seat_ids(["K10", "K9"]), "K9, K10")

    def test_zero_padded_labels(self):
        self.assertEqual(_seat_ids(["D04", "D03", "D12"]), "D03, D04, D12")

    def test_mixed_rows(self):
        self.assertEqual(_seat_ids(["B2", "A10", "A2"]), "A2, A10, B2")

    def test_key_handles_no_digits(self):
        self.assertEqual(_seat_key("wheelchair"), ("wheelchair", 0))


class TestFormatShow(unittest.TestCase):
    def test_includes_hall_time_price_and_left(self):
        show = Showtime(
            id="s1",
            movie="The Hunger Games",
            hall="Hall 2 (Royal)",
            venue="Centrepoint, Uttara",
            starts_at=datetime(2026, 12, 4, 19, 15),
            format="2D",
            price="৳1,800",
            seats_left=46,
        )
        line = _fmt_show(show, with_date=True)
        self.assertIn("Hall 2 (Royal)", line)
        self.assertIn("19:15", line)
        self.assertIn("৳1,800", line)
        self.assertIn("46 left", line)


if __name__ == "__main__":
    unittest.main()
