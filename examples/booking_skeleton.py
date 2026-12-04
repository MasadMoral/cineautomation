"""Template for a real site's booking flow.

Drop the finished module in ``cine/adapters/<name>.py`` next to an ``Adapter``
class (see adapter_skeleton.py) and a ``LOGIN = FormLogin(...)`` if the site
needs an account. The CLI then runs:

    python3 -m cine buy --adapter <name> --movie "..." --hall "..." --yes

Keep ``reserve`` and ``poll`` reading status from the site, not from guesses:
the whole point is that a failed hold falls back to the next block.
"""

from __future__ import annotations

from datetime import datetime

from cine.adapters.base import Showtime
from cine.booking import PaymentMethod, Reservation


class Booking:
    def __init__(self, http) -> None:
        self.http = http  # cine.netsession.HttpSession, already logged in

    def reserve(self, showtime: Showtime, seat_ids: list[str]) -> Reservation:
        # 1) Create the order and attach the seats. Many sites need a
        #    per-seat "hold" call first; do that here.
        data = self.http.post_json(
            "/api/orders",
            {
                "sessionId": showtime.id,
                "seats": seat_ids,
                # "ticketTypeId": 1,
            },
        )
        order = data["order"]  # TODO: real shape
        return Reservation(
            order_id=str(order["id"]),
            seats=seat_ids,
            status="held",
            total=str(order.get("total")),
            expires_at=datetime.fromisoformat(order["expiresAt"]),
            raw=order,
        )

    def pay(self, reservation: Reservation, method: PaymentMethod) -> Reservation:
        if method.kind == "saved_card":
            # Only a site-issued token. If the site answers "3ds_required",
            # stop and surface the challenge URL; do not try to solve it.
            data = self.http.post_json(
                f"/api/orders/{reservation.order_id}/pay",
                {"method": "saved_card", "token": method.token},
            )
            reservation.status = "paid" if data.get("ok") else "failed"
            return reservation

        # handoff / wallet: ask for a payment session and give the human the URL.
        data = self.http.post_json(
            f"/api/orders/{reservation.order_id}/payment-session",
            {"method": "wallet" if method.kind == "wallet" else "card"},
        )
        reservation.status = "pending_payment"
        reservation.payment_url = data["redirectUrl"]
        return reservation

    def poll(self, reservation: Reservation) -> Reservation:
        data = self.http.get_json(f"/api/orders/{reservation.order_id}")
        status = str(data.get("status", "")).lower()
        mapping = {
            "paid": "paid",
            "confirmed": "paid",
            "held": "held",
            "pending": "pending_payment",
            "expired": "expired",
            "cancelled": "failed",
        }
        reservation.status = mapping.get(status, reservation.status)
        return reservation
