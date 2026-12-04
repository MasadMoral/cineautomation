"""Reserve seats, then pay — with a deliberate line around card data.

A ``BookingFlow`` has three calls: ``reserve``, ``pay``, ``poll``. Implement it
against a real site's endpoints and the CLI buys tickets without a browser.

Payment rules enforced here:

* ``handoff``     -> create the order, hand back the gateway URL/QR. You tap it.
* ``saved_card``  -> only a site-issued token (``tok_...``) is accepted. A raw
                     card number is rejected outright: it never belongs in a
                     script, a log, or this process.
* ``wallet``      -> same as handoff; PIN/OTP stays with the human.

3-D Secure / OTP cannot be automated. That is the bank's control working, not a
bug to route around.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from .adapters.base import Showtime

PAN_RE = re.compile(r"^\d{13,19}$")


class PaymentUnavailable(RuntimeError):
    """Checkout cannot be completed automatically for this site."""


@dataclass
class PaymentMethod:
    kind: str  # "handoff" | "saved_card" | "wallet"
    token: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in ("handoff", "saved_card", "wallet"):
            raise ValueError(f"unknown payment kind: {self.kind}")
        if self.token:
            compact = re.sub(r"[\s-]", "", self.token)
            if PAN_RE.match(compact):
                raise ValueError(
                    "that looks like a card number - refusing it. "
                    "Use a site-issued saved-card token (tok_...) instead."
                )


@dataclass
class Reservation:
    order_id: str
    seats: list[str]
    status: str = "held"  # held | pending_payment | paid | failed | expired
    total: str | None = None
    expires_at: datetime | None = None
    payment_url: str | None = None
    raw: dict = field(default_factory=dict)

    @property
    def is_final(self) -> bool:
        return self.status in ("paid", "failed", "expired")


class BookingFlow(Protocol):
    def reserve(self, showtime: Showtime, seat_ids: list[str]) -> Reservation: ...

    def pay(self, reservation: Reservation, method: PaymentMethod) -> Reservation: ...

    def poll(self, reservation: Reservation) -> Reservation: ...


class MockBooking:
    """Offline stand-in: holds seats, fakes a gateway, confirms after a few polls."""

    def __init__(self, hold_minutes: int = 10, polls_until_paid: int = 3) -> None:
        self.hold_minutes = hold_minutes
        self.polls_until_paid = polls_until_paid

    def reserve(self, showtime: Showtime, seat_ids: list[str]) -> Reservation:
        return Reservation(
            order_id=f"MOCK-{secrets.token_hex(3).upper()}",
            seats=list(seat_ids),
            status="held",
            total=f"{len(seat_ids) * 6.5:.2f}",
            expires_at=datetime.now() + timedelta(minutes=self.hold_minutes),
        )

    def pay(self, reservation: Reservation, method: PaymentMethod) -> Reservation:
        if method.kind == "saved_card":
            reservation.status = "paid"
            reservation.raw["paid_with"] = "saved_card_token"
            return reservation

        reservation.status = "pending_payment"
        reservation.payment_url = (
            f"https://pay.example-gateway.test/checkout/{reservation.order_id}"
        )
        reservation.raw["polls"] = 0
        return reservation

    def poll(self, reservation: Reservation) -> Reservation:
        if reservation.status != "pending_payment":
            return reservation
        polls = reservation.raw.get("polls", 0) + 1
        reservation.raw["polls"] = polls
        if polls >= self.polls_until_paid:
            reservation.status = "paid"
        return reservation
