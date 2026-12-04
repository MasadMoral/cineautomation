"""Cinema site adapters.

Every real site is different, so the scraping logic lives behind one tiny
interface. Implement these three things for your cinema and the rest of the
tool (ranking, monitoring, notifications) works unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from ..models import SeatMap


@dataclass
class Showtime:
    id: str
    movie: str
    hall: str
    starts_at: datetime
    url: str | None = None
    format: str | None = None  # e.g. "IMAX", "2D", "Dolby"
    language: str | None = None
    venue: str | None = None
    seats_left: int | None = None
    price: str | None = None
    bookable: bool = True
    # Optional per-category prices from the inventory feed, e.g.
    # [{"category": "premium", "price": 55000}], in paisa.
    pricing: list[dict] | None = None

    def __str__(self) -> str:
        when = self.starts_at.strftime("%a %d %b %H:%M")
        where = f"{self.hall} · {self.venue}" if self.venue else self.hall
        extras = " · ".join(x for x in (self.format, self.language) if x)
        bits = [self.movie, where, when]
        if extras:
            bits.append(extras)
        if self.price:
            bits.append(self.price)
        if self.seats_left is not None:
            bits.append(f"{self.seats_left} left")
        if not self.bookable:
            bits.append("not bookable")
        return " · ".join(bits)


@runtime_checkable
class CinemaAdapter(Protocol):
    """The only surface a site integration has to provide."""

    def list_showtimes(
        self, movie: str | None = None, date: str | None = None
    ) -> list[Showtime]:
        """Showtimes, optionally filtered by movie title and ISO date."""
        ...

    def seat_map(self, showtime: Showtime) -> SeatMap:
        """Current seat availability for one showtime."""
        ...
