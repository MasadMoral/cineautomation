"""Star Cineplex (starcineplex.com) adapter.

Public endpoints - no account needed:
    GET {API}/catalog/api/movies
    GET {API}/catalog/api/venues
    GET {API}/catalog/api/halls
    GET {API}/inventory/api/shows
    GET {API}/inventory/api/shows/{showId}/availability

Seat holds live in the inventory gateway (they work signed in or as a guest):
    POST {API}/inventory/api/shows/{showId}/lock-seats
    POST {API}/inventory/api/shows/{showId}/extend-lock
    POST {API}/inventory/api/shows/{showId}/release-seats

Checkout is a Next.js server action on the website, called with the browser
session cookies. It quotes the held order and starts the SSLCommerz payment:
    POST {WEB}/checkout   headers: Next-Action: <quote/pay action id>
The gateway URL it returns is where a human finishes card/OTP/3-D Secure.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone

from ..auth import CookieAuth, SessionExpired
from ..booking import PaymentMethod, PaymentUnavailable, Reservation
from ..models import Row, Seat, SeatKind, SeatMap, SeatStatus
from ..netsession import HttpSession
from .base import Showtime

API = "https://api.kichole.com"
WEB = "https://starcineplex.com"

# Next.js server-action ids, read from the checkout bundle. They are build
# hashes, not secrets, and change when Star deploys a new build.  If Star ships
# a new build these go stale and every call returns HTTP 409 ("Server Action
# unavailable"); the Booking then re-reads the live bundle and retries once.
ACTION_QUOTE = "40d6d048e392aed393f0827e7f5a39efd78569ec74"
ACTION_PAY = "406a825baae6b3ceac0ac81851f64b6f2ae8c56fd8"
QUOTE_ACTION_NAMES = ("quoteDirectOrder", "quoteOrder", "quote")
PAY_ACTION_NAMES = ("startDirectPayment", "startPayment", "payDirectOrder")

_SERVER_REF_RE = re.compile(r"createServerReference\)?\((.*?)\)", re.S)
_HEX_ID_RE = re.compile(r'"([0-9a-f]{40,42})"')
_SERVER_NAME_RE = re.compile(r'"([A-Za-z][A-Za-z0-9_]*)"')
_CHUNK_RE = re.compile(r"(?:/_next/)?static/chunks/[A-Za-z0-9_\-./]+?\.js")


def server_actions_from_js(text: str) -> dict[str, str]:
    """Map ``createServerReference("<hash>", ..., "<name>")`` names to hashes."""
    found: dict[str, str] = {}
    for match in _SERVER_REF_RE.finditer(text or ""):
        args = match.group(1)
        action_id = _HEX_ID_RE.search(args)
        names = _SERVER_NAME_RE.findall(args)
        if action_id and names:
            found[names[-1]] = action_id.group(1)
    return found


def _chunk_paths(text: str) -> list[str]:
    out: list[str] = []
    for match in _CHUNK_RE.findall(text or ""):
        path = match if match.startswith("/") else "/_next/" + match
        if path not in out:
            out.append(path)
    return out


def discover_server_actions(web: HttpSession, max_chunks: int = 60) -> dict[str, str]:
    """Read the live checkout page + JS chunks and return action name -> hash."""
    try:
        page = web.request("GET", "/checkout")
    except Exception:  # noqa: BLE001 - discovery is best effort
        return {}
    if page.status_code >= 400:
        return {}
    actions = server_actions_from_js(page.text)
    queue = _chunk_paths(page.text)
    seen: set[str] = set()
    while queue and len(seen) < max_chunks:
        path = queue.pop(0)
        if path in seen:
            continue
        seen.add(path)
        try:
            chunk = web.request("GET", path)
        except Exception:  # noqa: BLE001 - skip a broken chunk
            continue
        if chunk.status_code != 200:
            continue
        actions.update(server_actions_from_js(chunk.text))
        if any(name in actions for name in QUOTE_ACTION_NAMES) and any(
            name in actions for name in PAY_ACTION_NAMES
        ):
            break
        queue.extend(path for path in _chunk_paths(chunk.text) if path not in seen)
    return actions


STATUS_MAP = {
    "available": SeatStatus.AVAILABLE,
    "free": SeatStatus.AVAILABLE,
    "booked": SeatStatus.TAKEN,
    "sold": SeatStatus.TAKEN,
    "reserved": SeatStatus.TAKEN,
    "locked": SeatStatus.TAKEN,
    "held": SeatStatus.TAKEN,
    "blocked": SeatStatus.BLOCKED,
    "unavailable": SeatStatus.BLOCKED,
    "closed": SeatStatus.BLOCKED,
    "notforsale": SeatStatus.BLOCKED,
    "broken": SeatStatus.BROKEN,
    "wheelchair": SeatStatus.WHEELCHAIR,
}

KIND_MAP = {
    "regular": SeatKind.STANDARD,
    "standard": SeatKind.STANDARD,
    "premium": SeatKind.PREMIUM,
    "vip": SeatKind.PREMIUM,
    "royal": SeatKind.PREMIUM,
    "couple": SeatKind.PREMIUM,
    "recliner": SeatKind.RECLINER,
    "semi-recliner": SeatKind.RECLINER,
    "lounger": SeatKind.RECLINER,
    "regular-lounger": SeatKind.RECLINER,
}


def _taka(paisa: int | float) -> str:
    value = paisa / 100
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


def _price(price_range: dict | None) -> str | None:
    if not price_range:
        return None
    low = price_range.get("minPaisa")
    high = price_range.get("maxPaisa")
    if low is None:
        return None
    if high is None or high == low:
        return f"৳{_taka(low)}"
    return f"৳{_taka(low)}-{_taka(high)}"


def _kind(category: str | None) -> SeatKind:
    return KIND_MAP.get((category or "").strip().lower(), SeatKind.STANDARD)


def _seat_status(raw: str | None, wheelchair: bool) -> SeatStatus:
    status = STATUS_MAP.get((raw or "").strip().lower(), SeatStatus.BLOCKED)
    if wheelchair and status is SeatStatus.AVAILABLE:
        return SeatStatus.WHEELCHAIR
    return status


class Adapter:
    def __init__(self, http: HttpSession | None = None) -> None:
        self.http = http or HttpSession(API)
        self._movies: list[dict] | None = None
        self._venues: list[dict] | None = None
        self._halls: list[dict] | None = None

    # -- catalog ---------------------------------------------------------
    def movies(self, query: str | None = None) -> list[dict]:
        if self._movies is None:
            self._movies = self.http.get_json("/catalog/api/movies")
        if not query:
            return self._movies
        needle = query.lower()
        return [
            m
            for m in self._movies
            if needle in (m["title"].get("en") or "").lower()
            or needle in (m["title"].get("bn") or "").lower()
        ]

    def venues(self, query: str | None = None) -> list[dict]:
        if self._venues is None:
            self._venues = self.http.get_json("/catalog/api/venues")
        if not query:
            return self._venues
        needle = query.lower()
        return [
            v
            for v in self._venues
            if needle in (v["name"].get("en") or "").lower()
            or needle in (v["address"].get("en") or "").lower()
        ]

    def halls(self, venue_id: str | None = None) -> list[dict]:
        if self._halls is None:
            self._halls = self.http.get_json("/catalog/api/halls")
        if venue_id is None:
            return self._halls
        return [h for h in self._halls if h.get("venueId") == venue_id]

    # -- CinemaAdapter ---------------------------------------------------
    def list_showtimes(
        self, movie: str | None = None, date: str | None = None
    ) -> list[Showtime]:
        movie_ids = {m["id"] for m in self.movies(movie)} if movie else None
        titles = {m["id"]: m["title"].get("en", "") for m in self.movies()}
        venues = {v["id"]: (v["name"].get("en") or "") for v in self.venues()}
        halls = {h["id"]: (h["name"].get("en") or "") for h in self.halls()}

        shows = self.http.get_json("/inventory/api/shows")
        out: list[Showtime] = []
        for show in shows:
            if movie_ids is not None and show["movieId"] not in movie_ids:
                continue
            if date and show.get("date") != date:
                continue
            try:
                starts_at = datetime.fromisoformat(f"{show['date']}T{show['time']}")
            except (KeyError, ValueError):
                continue

            available = show.get("availableSeats") or 0
            status = str(show.get("status", "")).lower()
            out.append(
                Showtime(
                    id=show["id"],
                    movie=titles.get(show["movieId"], show["movieId"]),
                    hall=halls.get(show.get("hallId"), show.get("hallId", "")),
                    venue=venues.get(show.get("venueId"), ""),
                    starts_at=starts_at,
                    format=show.get("format"),
                    language=(show.get("language") or "").upper() or None,
                    url=f"{WEB}/shows/{show['id']}/seats",
                    seats_left=available,
                    price=_price(show.get("priceRange")),
                    bookable=status in {"selling", "onsale", "on_sale"} and available > 0,
                )
            )
        out.sort(key=lambda s: s.starts_at)
        return out

    def seat_map(self, showtime: Showtime) -> SeatMap:
        data = self.http.get_json(
            f"/inventory/api/shows/{showtime.id}/availability"
        )

        groups: dict[str, list[Seat]] = {}
        for raw in data.get("seats", []):
            seat = Seat(
                id=str(raw.get("seatId") or raw.get("label")),
                row=str(raw["row"]),
                col=int(raw["column"]),
                status=_seat_status(raw.get("status"), bool(raw.get("wheelchair"))),
                kind=_kind(raw.get("category")),
                label=raw.get("label"),
            )
            groups.setdefault(seat.row, []).append(seat)

        rows = [
            Row(label=label, seats=sorted(seats, key=lambda s: s.col))
            for label, seats in sorted(groups.items())
        ]

        return SeatMap(
            rows=rows,
            meta={
                "show_id": showtime.id,
                "available_seats": data.get("availableSeats"),
                "booked_seats": data.get("bookedSeats"),
                "online_sales_open": data.get("onlineSalesOpen"),
                "sales_window_open": data.get("salesWindowOpen"),
                "orientation": data.get("orientation"),
                "aisles": data.get("aisleLayout"),
            },
        )


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.replace("Z", "+00:00")
    # Some .NET timestamps carry seven fractional digits; fromisoformat accepts
    # at most six before Python 3.11.
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _rsc_result(text: str) -> dict:
    """Pull the action's JSON payload out of a React Server Components stream.

    A response looks like::

        0:{"a":"$@1","q":"","i":false,"b":"..."}
        1:{"ok":true,...}

    Each line is ``<id>:<json>``; the last object that has an ``ok``/``error``
    key is the action result.
    """
    result: dict | None = None
    # Split on "\n" only.  ``str.splitlines()`` also breaks on U+0085 and
    # friends, and Bengali venue names decoded as Latin-1 contain U+0085 --
    # which used to cut a perfectly good ``{"ok":true,...}`` line in half.
    for line in (text or "").split("\n"):
        line = line.rstrip("\r")
        _, sep, payload = line.partition(":")
        if not sep or not payload.strip():
            continue
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and ("ok" in data or "error" in data):
            result = data
    if result is None:
        raise PaymentUnavailable(
            "the checkout service returned an unexpected response; "
            "Star may have shipped a new build. Re-capture the checkout request."
        )
    return result


_ERRORS = {
    "SIGN_IN_REQUIRED": "sign in again and re-export cookies.txt",
    "ORDER_INVALID": "the seat hold expired or the order is no longer valid",
    "MISSING_LOCK": "the seat hold expired before checkout",
    "MISSING_CONTACT": "a phone number is required for this booking",
    "TERMS_NOT_ACCEPTED": "the terms were not accepted",
    "PRICE_CHANGED": "the price changed; review the new total",
    "CHARGE_MISMATCH": "the total changed; review the new total",
    "SESSION_UNAVAILABLE": "the payment service is unavailable right now",
    "INITIATE_FAILED": "the payment gateway refused to start the session",
    "CROSS_SITE": "the payment request was rejected as cross-site; reload and try again",
}


def _error_message(data: dict) -> str:
    code = data.get("error") or "unknown"
    detail = _ERRORS.get(code, data.get("message") or "")
    return f"{code}: {detail}" if detail else str(code)


class CheckoutUnavailable(PaymentUnavailable):
    """The site-wide checkout action is unavailable (usually a new build).

    This is not a lost-seat race: no block can succeed until the action ids are
    refreshed, so callers should stop trying blocks for this scan.
    """


class Booking:
    """Hold seats through inventory, then start the site's payment session.

    The final step is a payment-gateway URL (SSLCommerz). Card details and the
    OTP/3-D Secure prompt stay in the browser; no card data ever enters here.
    """

    supports_payment = True

    def __init__(
        self,
        auth: CookieAuth | None = None,
        http: HttpSession | None = None,
        web: HttpSession | None = None,
    ) -> None:
        self.auth = auth or CookieAuth()
        self.http = http or HttpSession(API)
        self.web = web or self.auth.session
        self.phone = os.environ.get("CINE_PHONE", "").strip()
        self._actions: dict[str, str] = {}

    # -- transport -------------------------------------------------------
    def _token(self, required: bool = False) -> str | None:
        try:
            return self.auth.token()
        except SessionExpired:
            if required:
                raise
            return None

    def signed_in(self) -> bool:
        """True when cookies.txt can mint an API token."""
        try:
            self._token(required=True)
            return True
        except SessionExpired:
            return False

    def _headers(self, signed_in: bool = False) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Origin": WEB,
            "Referer": f"{WEB}/",
        }
        token = self._token(required=signed_in)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _post(self, path: str, payload: dict, signed_in: bool = False) -> dict:
        headers = self._headers(signed_in)
        resp = self.http.request("POST", path, json_body=payload, headers=headers)
        if resp.status_code in (401, 403) and "Authorization" in headers:
            headers["Authorization"] = f"Bearer {self._token(required=True)}"
            resp = self.http.request("POST", path, json_body=payload, headers=headers)
        if resp.status_code >= 400:
            try:
                detail = resp.json()
            except ValueError:
                detail = resp.text[:300]
            raise PaymentUnavailable(f"{resp.status_code} from {path}: {detail}")
        return resp.json() if resp.content else {}

    def _action_id(self, kind: str) -> str:
        names = QUOTE_ACTION_NAMES if kind == "quote" else PAY_ACTION_NAMES
        for name in names:
            if name in self._actions:
                return self._actions[name]
        return ACTION_QUOTE if kind == "quote" else ACTION_PAY

    def _refresh_actions(self) -> bool:
        """Re-read the live checkout bundle after a stale-action 409."""
        try:
            found = discover_server_actions(self.web)
        except Exception:  # noqa: BLE001 - keep the original error if this fails
            return False
        if not found:
            return False
        self._actions = found
        return True

    def _action(
        self,
        action_id: str,
        payload: dict,
        *,
        kind: str | None = None,
        allow_refresh: bool = True,
    ) -> dict:
        resp = self.web.request(
            "POST",
            "/checkout",
            data=json.dumps([payload]).encode(),
            headers={
                "Content-Type": "text/plain;charset=UTF-8",
                "Accept": "text/x-component",
                "Next-Action": action_id,
                "Origin": WEB,
                "Referer": f"{WEB}/checkout",
            },
        )
        if resp.status_code >= 400:
            stale = resp.status_code == 409 or "Server Action unavailable" in (
                resp.text or ""
            )
            if allow_refresh and kind and stale and self._refresh_actions():
                fresh = self._action_id(kind)
                if fresh and fresh != action_id:
                    return self._action(
                        fresh, payload, kind=kind, allow_refresh=False
                    )
            message = (
                f"checkout action failed with HTTP {resp.status_code}: "
                f"{resp.text[:300]}"
            )
            if stale:
                raise CheckoutUnavailable(message)
            raise PaymentUnavailable(message)
        # Next.js action responses are UTF-8 but arrive as
        # ``text/x-component`` with no charset, so requests would decode them
        # as Latin-1.  Decode explicitly to keep Bengali text intact.
        body = resp.content.decode("utf-8", "replace") if resp.content else resp.text
        return _rsc_result(body)

    # -- holds -----------------------------------------------------------
    def reserve(self, showtime: Showtime, seat_ids: list[str]) -> Reservation:
        ticket = str(uuid.uuid4())
        token = self._token()
        data = self._post(
            f"/inventory/api/shows/{showtime.id}/lock-seats",
            {
                "ticketId": ticket,
                "bookingId": ticket,
                "seatIds": list(seat_ids),
                "durationMinutes": 4,
            },
            signed_in=bool(token),
        )
        expires_raw = data.get("expiresAt") or data.get("ExpiresAt")
        return Reservation(
            order_id=ticket,
            seats=list(seat_ids),
            status="held",
            expires_at=_parse_dt(expires_raw),
            raw={
                "show_id": showtime.id,
                "ticket_id": ticket,
                "hold_expires_at": expires_raw,
                "signed_in": bool(token),
                **data,
            },
        )

    def extend(self, reservation: Reservation) -> Reservation:
        show_id = reservation.raw.get("show_id")
        if not show_id:
            return reservation
        data = self._post(
            f"/inventory/api/shows/{show_id}/extend-lock",
            {"ticketId": reservation.order_id, "seatIds": reservation.seats},
        )
        failed = data.get("failedSeats") or data.get("FailedSeats") or []
        if failed:
            raise PaymentUnavailable(
                "these seats are no longer held: " + ", ".join(map(str, failed))
            )
        expires_raw = data.get("extendedUntil") or data.get("ExtendedUntil")
        if expires_raw:
            reservation.raw["hold_expires_at"] = expires_raw
            reservation.expires_at = _parse_dt(expires_raw)
        return reservation

    def release(self, reservation: Reservation) -> dict:
        show_id = reservation.raw.get("show_id")
        if not show_id:
            return {}
        return self._post(
            f"/inventory/api/shows/{show_id}/release-seats",
            {
                "ticketId": reservation.order_id,
                "bookingId": reservation.order_id,
                "seatIds": reservation.seats,
            },
        )

    # -- checkout --------------------------------------------------------
    def _quote(self, reservation: Reservation) -> dict:
        held = reservation.raw.get("hold_expires_at")
        if not held and reservation.expires_at:
            held = reservation.expires_at.astimezone(timezone.utc).isoformat()
        data = self._action(
            self._action_id("quote"),
            {
                "showId": reservation.raw["show_id"],
                "seatIds": list(reservation.seats),
                "holdExpiresAt": held,
                "food": [],
            },
            kind="quote",
        )
        if not data.get("ok"):
            raise PaymentUnavailable(_error_message(data))
        return data["order"]

    def _psp(self, org_id: str | None) -> str:
        if not org_id:
            return "sslcommerz"
        try:
            data = self.http.get_json(
                f"/ticketing/api/payments/methods?orgId={org_id}",
                headers={"Accept": "application/json", "Origin": WEB},
            )
        except Exception:  # noqa: BLE001 - fall back to the known provider
            return "sslcommerz"
        methods = data.get("methods") or []
        return methods[0].get("psp") or "sslcommerz" if methods else "sslcommerz"

    def _terms_version(self, org_id: str | None) -> int | None:
        if not org_id:
            return None
        try:
            data = self.http.get_json(
                f"/cms/api/checkout-terms/{org_id}",
                headers={"Accept": "application/json", "Origin": WEB},
            )
        except Exception:  # noqa: BLE001
            return None
        version = data.get("version")
        return version if isinstance(version, int) else None

    def pay(self, reservation: Reservation, method: PaymentMethod) -> Reservation:
        if method.kind == "saved_card":
            raise PaymentUnavailable(
                "Star Cineplex does not expose a saved-card token to this flow; "
                "use the handoff link and pay in the browser."
            )
        self._token(required=True)  # checkout needs a real session

        order = self._quote(reservation)
        org_id = order.get("orgId")
        total = order.get("totalPaisa")
        phone = (self.phone or os.environ.get("CINE_PHONE", "")).strip()
        if not phone:
            raise PaymentUnavailable(
                "a phone number is required for the booking. "
                "Re-run with --phone 01XXXXXXXXX (or set CINE_PHONE)."
            )

        payload = {
            "showId": reservation.raw["show_id"],
            "seatIds": list(reservation.seats),
            "lockTicketId": reservation.raw.get("lock_ticket_id", reservation.order_id),
            "psp": self._psp(org_id),
            "termsAccepted": True,
            "termsVersion": self._terms_version(org_id),
            "typedPhone": phone,
            "shownTotalPaisa": total,
            "lang": "en",
            "food": [],
        }
        data = self._action(self._action_id("pay"), payload, kind="pay")
        if not data.get("ok"):
            raise PaymentUnavailable(_error_message(data))

        reservation.status = "pending_payment"
        if isinstance(total, int):
            reservation.total = f"৳{total / 100:,.0f}"
        reservation.payment_url = data.get("checkoutUrl")
        reservation.raw.update(
            {
                "txn_id": data.get("txnId"),
                "lock_ticket_id": data.get("lockTicketId", payload["lockTicketId"]),
                "order": order,
                "psp": payload["psp"],
            }
        )
        return reservation

    def cancel_payment(self, reservation: Reservation) -> dict:
        txn = reservation.raw.get("txn_id")
        if not txn:
            return {}
        ticket = reservation.raw.get("lock_ticket_id") or reservation.order_id
        try:
            headers = self._headers(signed_in=True)
            resp = self.http.request(
                "POST",
                f"/ticketing/api/payments/{txn}/cancel?lockTicketId={ticket}",
                json_body={},
                headers=headers,
            )
            return resp.json() if resp.ok and resp.content else {}
        except Exception:  # noqa: BLE001 - cleanup is best effort
            return {}

    def poll(self, reservation: Reservation) -> Reservation:
        txn = reservation.raw.get("txn_id")
        if not txn:
            return reservation
        try:
            headers = self._headers(signed_in=True)
            data = self.http.get_json(
                f"/ticketing/api/payments/intent/{txn}", headers=headers
            )
        except Exception:  # noqa: BLE001 - keep the current status
            return reservation
        status = str(data.get("status", "")).strip().lower()
        if status in {"paid", "succeeded", "success", "confirmed", "settled"}:
            reservation.status = "paid"
        elif status in {"failed", "refunded", "refundfailed"}:
            reservation.status = "failed"
        elif status in {"expired"}:
            reservation.status = "expired"
        return reservation
