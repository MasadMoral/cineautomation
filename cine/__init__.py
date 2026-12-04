"""Seat picking for cinema sites: scrape, rank, monitor."""

from .models import Row, Seat, SeatKind, SeatMap, SeatStatus
from .ranking import RankingConfig, SeatBlock, pick_best, pick_best_blocks

__all__ = [
    "Row",
    "Seat",
    "SeatKind",
    "SeatMap",
    "SeatStatus",
    "RankingConfig",
    "SeatBlock",
    "pick_best",
    "pick_best_blocks",
]

__version__ = "0.1.0"
