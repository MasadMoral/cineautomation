"""Core data model: halls, rows, seats, and their seat maps."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class SeatStatus(str, Enum):
    AVAILABLE = "available"
    TAKEN = "taken"
    BROKEN = "broken"
    BLOCKED = "blocked"  # gap in the grid: aisle, wall, or not a real seat
    WHEELCHAIR = "wheelchair"
    COMPANION = "companion"


class SeatKind(str, Enum):
    STANDARD = "standard"
    PREMIUM = "premium"
    RECLINER = "recliner"


@dataclass(frozen=True)
class Seat:
    id: str
    row: str
    col: int
    status: SeatStatus = SeatStatus.AVAILABLE
    kind: SeatKind = SeatKind.STANDARD
    label: str | None = None

    @property
    def is_seatable(self) -> bool:
        return self.status in (SeatStatus.AVAILABLE, SeatStatus.WHEELCHAIR)

    @property
    def is_wheelchair(self) -> bool:
        return self.status is SeatStatus.WHEELCHAIR

    def __str__(self) -> str:
        return f"{self.row}{self.col}"

    @classmethod
    def from_dict(cls, d: dict, default_row: str = "") -> "Seat":
        row = str(d.get("row", default_row))
        col = int(d["col"])
        status = _parse_enum(SeatStatus, d.get("status"), SeatStatus.BLOCKED)
        kind = _parse_enum(SeatKind, d.get("kind"), SeatKind.STANDARD)
        return cls(
            id=str(d.get("id", f"{row}{col}")),
            row=row,
            col=col,
            status=status,
            kind=kind,
            label=d.get("label"),
        )


def _parse_enum(enum_cls, value, default):
    if value is None:
        return default
    try:
        return enum_cls(str(value).lower())
    except ValueError:
        return default


@dataclass
class Row:
    label: str
    seats: list[Seat] = field(default_factory=list)

    @property
    def cols(self) -> set[int]:
        """Every column that physically exists in this row (aisle gaps excluded)."""
        return {s.col for s in self.seats if s.status is not SeatStatus.BLOCKED}


@dataclass
class SeatMap:
    """A hall laid out as rows ordered front-to-back.

    ``rows[0]`` is the row closest to the screen when ``screen_side == "front"``.
    That ordering is what lets the ranker talk about "two thirds back".
    """

    rows: list[Row]
    screen_side: str = "front"
    meta: dict = field(default_factory=dict)

    def _cols(self) -> list[int]:
        return [
            s.col
            for r in self.rows
            for s in r.seats
            if s.status is not SeatStatus.BLOCKED
        ]

    @property
    def min_col(self) -> int:
        cols = self._cols()
        return min(cols) if cols else 1

    @property
    def max_col(self) -> int:
        cols = self._cols()
        return max(cols) if cols else 1

    @property
    def width(self) -> int:
        return self.max_col - self.min_col + 1

    @property
    def seat_count(self) -> int:
        return sum(1 for r in self.rows for s in r.seats if s.status is not SeatStatus.BLOCKED)

    @property
    def available_count(self) -> int:
        return sum(
            1
            for r in self.rows
            for s in r.seats
            if s.status in (SeatStatus.AVAILABLE, SeatStatus.WHEELCHAIR)
        )

    @classmethod
    def from_dict(cls, data: dict) -> "SeatMap":
        rows = []
        for r in data.get("rows", []):
            label = str(r.get("label", r.get("row", "")))
            seats = [Seat.from_dict(s, default_row=label) for s in r.get("seats", [])]
            rows.append(Row(label=label, seats=seats))
        return cls(rows=rows, screen_side=data.get("screen_side", "front"))
