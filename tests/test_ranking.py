"""Tests for the seat ranking, built from hand-made halls."""

from __future__ import annotations

import unittest

from cine.models import Row, Seat, SeatKind, SeatMap, SeatStatus
from cine.ranking import RankingConfig, pick_best, pick_best_blocks


def make_map(
    sizes: list[int],
    taken: set[tuple[str, int]] | None = None,
    wheelchair: set[tuple[str, int]] | None = None,
    labels: str = "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
) -> SeatMap:
    taken = taken or set()
    wheelchair = wheelchair or set()
    rows = []
    for i, ncols in enumerate(sizes):
        label = labels[i]
        seats = []
        for col in range(1, ncols + 1):
            status = SeatStatus.AVAILABLE
            if (label, col) in taken:
                status = SeatStatus.TAKEN
            elif (label, col) in wheelchair:
                status = SeatStatus.WHEELCHAIR
            seats.append(Seat(id=f"{label}{col}", row=label, col=col, status=status))
        rows.append(Row(label=label, seats=seats))
    return SeatMap(rows=rows)


class TestBestBlock(unittest.TestCase):
    def test_picks_centre_block_in_the_middle_rows(self):
        seat_map = make_map([20] * 10)
        block = pick_best(seat_map, 2)
        self.assertIsNotNone(block)
        self.assertEqual(block.row, "G")  # index 6 of 9 is closest to 65% back
        self.assertEqual(block.cols, [10, 11])  # exactly centred in a 20-wide hall

    def test_falls_back_to_next_best_when_centre_is_taken(self):
        seat_map = make_map([20] * 10, taken={("G", 10), ("G", 11)})
        block = pick_best(seat_map, 2)
        self.assertIsNotNone(block)
        centre = sum(block.cols) / 2
        self.assertLessEqual(abs(centre - 10.5), 3.0)
        self.assertIn(block.row, ("F", "G", "H"))

    def test_block_never_crosses_an_aisle(self):
        # 20 columns with a physical gap at column 10 (an aisle).
        rows = []
        for i in range(10):
            label = "ABCDEFGHIJ"[i]
            seats = [
                Seat(id=f"{label}{c}", row=label, col=c)
                for c in range(1, 21)
                if c != 10
            ]
            rows.append(Row(label=label, seats=seats))
        seat_map = SeatMap(rows=rows)

        block = pick_best(seat_map, 3)
        self.assertIsNotNone(block)
        self.assertNotIn(10, block.cols)
        self.assertEqual(block.cols, sorted(block.cols))
        self.assertEqual(block.cols[-1] - block.cols[0], 2)  # truly consecutive

    def test_too_many_seats_returns_none(self):
        seat_map = make_map([20] * 10)
        self.assertIsNone(pick_best(seat_map, 25))

    def test_min_row_ratio_skips_the_front(self):
        seat_map = make_map([20] * 10)
        config = RankingConfig(min_row_ratio=0.4)
        block = pick_best(seat_map, 1, config)
        self.assertIsNotNone(block)
        index = [r.label for r in seat_map.rows].index(block.row)
        self.assertGreaterEqual(index, 4)

    def test_wheelchair_skipped_unless_allowed(self):
        seat_map = make_map(
            [5] * 3,
            taken={(r, c) for r in "ABC" for c in range(1, 6)} - {("B", 3)},
            wheelchair={("B", 3)},
        )
        self.assertIsNone(pick_best(seat_map, 1))
        block = pick_best(seat_map, 1, RankingConfig(allow_wheelchair=True))
        self.assertIsNotNone(block)
        self.assertEqual(block.ids, ["B3"])

    def test_premium_rows_win_a_tie(self):
        rows = []
        for label in "AB":
            seats = [
                Seat(id=f"{label}{c}", row=label, col=c)
                for c in range(1, 6)
            ]
            rows.append(Row(label=label, seats=seats))
        seat_map = SeatMap(rows=rows)
        config = RankingConfig(ideal_row_ratio=0.5, premium_bonus=0.5)
        # Mark the back row as premium, then it should beat the equally distant front row.
        rows[1].seats = [
            Seat(id=f"B{c}", row="B", col=c, kind=SeatKind.PREMIUM) for c in range(1, 6)
        ]
        block = pick_best(seat_map, 1, config)
        self.assertEqual(block.row, "B")

    def test_blocks_are_ranked_in_ascending_score(self):
        seat_map = make_map([20] * 12)
        blocks = pick_best_blocks(seat_map, 2, limit=8)
        self.assertEqual(len(blocks), 8)
        scores = [b.score for b in blocks]
        self.assertEqual(scores, sorted(scores))

    def test_describe_mentions_row_and_range(self):
        seat_map = make_map([20] * 10)
        block = pick_best(seat_map, 3)
        self.assertIn("row G", block.describe())
        self.assertIn("9-11", block.describe())


if __name__ == "__main__":
    unittest.main()
