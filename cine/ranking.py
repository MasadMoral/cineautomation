"""Pick the best *block* of N adjacent seats, with ranked fallbacks.

"Best" is a weighted heuristic, not a mystery: stay near the ideal distance
from the screen, stay horizontally centred, avoid hugging the side walls, and
prefer aisle access and premium rows. Every candidate block gets a score, the
lowest wins, and the rest come back as ordered fallbacks.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .models import Seat, SeatKind, SeatMap, SeatStatus


@dataclass
class RankingConfig:
    # 0.0 = front row, 1.0 = back row. ~0.65 is the classic "good seat".
    ideal_row_ratio: float = 0.65
    # Only consider rows inside this band (useful to skip the front rows).
    min_row_ratio: float = 0.0
    max_row_ratio: float = 1.0

    row_weight: float = 1.0
    col_weight: float = 1.0
    edge_weight: float = 0.15
    aisle_bonus: float = 0.04
    premium_bonus: float = 0.08

    allow_wheelchair: bool = False
    require_uniform_kind: bool = True


@dataclass
class SeatBlock:
    seats: list[Seat]
    score: float
    reasons: list[str] = field(default_factory=list)

    @property
    def row(self) -> str:
        return self.seats[0].row

    @property
    def cols(self) -> list[int]:
        return [s.col for s in self.seats]

    @property
    def ids(self) -> list[str]:
        return [s.id for s in self.seats]

    def describe(self) -> str:
        first, last = self.seats[0], self.seats[-1]
        where = f"row {first.row}, seats {first.col}"
        if len(self.seats) > 1:
            where += f"-{last.col}"
        notes = f" ({', '.join(self.reasons)})" if self.reasons else ""
        return f"{where}{notes}"


def _row_ratio(index: int, total: int) -> float:
    return index / (total - 1) if total > 1 else 0.0


def _usable(seat: Seat, config: RankingConfig) -> bool:
    if seat.status is SeatStatus.AVAILABLE:
        return True
    return seat.status is SeatStatus.WHEELCHAIR and config.allow_wheelchair


def _runs(row, config: RankingConfig) -> list[list[Seat]]:
    """Split a row into maximal runs of adjacent, seatable seats.

    A run breaks on a column gap (aisle) or, optionally, a change of seat kind,
    because you don't want a "block" that half-sits in the cheap seats.
    """
    seats = sorted((s for s in row.seats if _usable(s, config)), key=lambda s: s.col)
    runs: list[list[Seat]] = []
    current: list[Seat] = []
    for seat in seats:
        breaks = bool(current) and (
            seat.col != current[-1].col + 1
            or (config.require_uniform_kind and seat.kind is not current[-1].kind)
        )
        if breaks:
            runs.append(current)
            current = []
        current.append(seat)
    if current:
        runs.append(current)
    return runs


def _score_block(
    block: list[Seat],
    row_index: int,
    n_rows: int,
    min_col: int,
    max_col: int,
    row_cols: set[int],
    config: RankingConfig,
) -> tuple[float, list[str]]:
    ratio = _row_ratio(row_index, n_rows)
    ideal = config.ideal_row_ratio
    denom = max(ideal, 1.0 - ideal, 1e-9)
    row_dev = abs(ratio - ideal) / denom

    span = max(max_col - min_col, 1)
    center = (block[0].col + block[-1].col) / 2.0
    hall_center = (min_col + max_col) / 2.0
    col_dev = abs(center - hall_center) / (span / 2.0)

    # How close does any seat in the block get to a side wall?
    edge_pen = 0.0
    for seat in block:
        wall_distance = min(seat.col - min_col, max_col - seat.col)
        if wall_distance <= 0:
            edge_pen = max(edge_pen, 1.0)
        elif wall_distance == 1:
            edge_pen = max(edge_pen, 0.5)

    # An aisle next to either end of the block is a nice-to-have.
    ends = (block[0], block[-1])
    has_aisle = any(
        (s.col - 1) not in row_cols or (s.col + 1) not in row_cols for s in ends
    )

    kind = block[0].kind
    is_premium = kind in (SeatKind.PREMIUM, SeatKind.RECLINER)

    score = (
        config.row_weight * row_dev
        + config.col_weight * col_dev
        + config.edge_weight * edge_pen
        - config.aisle_bonus * (1.0 if has_aisle else 0.0)
        - config.premium_bonus * (1.0 if is_premium else 0.0)
    )

    reasons: list[str] = []
    if row_dev <= 0.20:
        reasons.append("good distance from screen")
    if col_dev <= 0.15:
        reasons.append("centred")
    elif col_dev >= 0.60:
        reasons.append("off to the side")
    if edge_pen >= 1.0:
        reasons.append("against side wall")
    if has_aisle:
        reasons.append("aisle access")
    if is_premium:
        reasons.append(kind.value)

    return score, reasons


def pick_best_blocks(
    seat_map: SeatMap,
    quantity: int,
    config: RankingConfig | None = None,
    limit: int = 5,
) -> list[SeatBlock]:
    """Return up to ``limit`` candidate blocks, best first."""
    if quantity < 1:
        raise ValueError("quantity must be at least 1")
    cfg = config or RankingConfig()
    n_rows = len(seat_map.rows)
    if n_rows == 0:
        return []

    min_col, max_col = seat_map.min_col, seat_map.max_col
    blocks: list[SeatBlock] = []

    for row_index, row in enumerate(seat_map.rows):
        ratio = _row_ratio(row_index, n_rows)
        if ratio < cfg.min_row_ratio - 1e-9 or ratio > cfg.max_row_ratio + 1e-9:
            continue

        row_cols = row.cols
        for run in _runs(row, cfg):
            if len(run) < quantity:
                continue
            for start in range(len(run) - quantity + 1):
                block = run[start : start + quantity]
                score, reasons = _score_block(
                    block, row_index, n_rows, min_col, max_col, row_cols, cfg
                )
                blocks.append(SeatBlock(seats=block, score=score, reasons=reasons))

    blocks.sort(
        key=lambda b: (round(b.score, 9), b.seats[0].row, b.seats[0].col)
    )
    return blocks[:limit]


def pick_best(
    seat_map: SeatMap,
    quantity: int,
    config: RankingConfig | None = None,
) -> SeatBlock | None:
    """The single best block, or None if nothing fits."""
    blocks = pick_best_blocks(seat_map, quantity, config, limit=1)
    return blocks[0] if blocks else None
