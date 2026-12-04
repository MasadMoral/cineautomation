"""A synthetic hall so the ranker and CLI can be exercised without a website."""

from __future__ import annotations

import random
import time
from datetime import datetime, timedelta

from ..models import Row, Seat, SeatKind, SeatMap, SeatStatus
from .base import Showtime

ROW_LABELS = "ABCDEFGHIJKLMN"


def build_hall(seed: int = 7, occupancy: float = 0.28, rows: int = 14, cols: int = 21) -> SeatMap:
    """A 14x21 hall with two aisles and recliner rows at the back."""
    rng = random.Random(seed)
    aisle_cols = {4, 18}  # no seat object here -> a physical gap
    out_rows: list[Row] = []

    for r in range(rows):
        label = ROW_LABELS[r]
        is_recliner = r >= rows - 3
        kind = SeatKind.RECLINER if is_recliner else SeatKind.STANDARD
        seats: list[Seat] = []
        for c in range(1, cols + 1):
            if c in aisle_cols:
                continue
            status = SeatStatus.AVAILABLE
            if r == 0 and c <= 2:
                status = SeatStatus.WHEELCHAIR
            elif rng.random() < occupancy:
                status = SeatStatus.TAKEN
            seats.append(
                Seat(
                    id=f"{label}{c}",
                    row=label,
                    col=c,
                    status=status,
                    kind=kind,
                )
            )
        out_rows.append(Row(label=label, seats=seats))

    return SeatMap(rows=out_rows)


class MockAdapter:
    """Stand-in adapter. ``vary`` shuffles occupancy on each poll."""

    def __init__(self, seed: int = 7, vary: bool = False) -> None:
        self.seed = seed
        self.vary = vary

    def list_showtimes(
        self, movie: str | None = None, date: str | None = None
    ) -> list[Showtime]:
        starts = datetime.now().replace(minute=0, second=0, microsecond=0) + timedelta(hours=3)
        shows = [
            Showtime(
                id="mock-imax",
                movie="Dune: Part Three",
                hall="Hall 4 · IMAX",
                starts_at=starts,
                format="IMAX",
                language="EN",
            ),
            Showtime(
                id="mock-standard",
                movie="Dune: Part Three",
                hall="Hall 2",
                starts_at=starts + timedelta(hours=2),
                format="2D",
                language="EN",
            ),
        ]
        if movie:
            shows = [s for s in shows if movie.lower() in s.movie.lower()]
        return shows

    def seat_map(self, showtime: Showtime) -> SeatMap:
        seed = self.seed if not self.vary else self.seed + int(time.time() // 15)
        return build_hall(seed=seed)
