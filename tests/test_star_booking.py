"""Star Cineplex hold + checkout actions, without touching the network."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

from cine.adapters.star import (
    ACTION_QUOTE,
    Booking,
    _parse_dt,
    _rsc_result,
    server_actions_from_js,
)
from cine.adapters.base import Showtime
from cine.booking import PaymentMethod, PaymentUnavailable

SHOW = Showtime(
    id="show-1",
    movie="The Hunger Games",
    hall="Hall 2 (Royal)",
    venue="Centrepoint, Uttara",
    starts_at=datetime(2026, 12, 4, 19, 15),
)


class FakeAuth:
    def __init__(self, token: str | None = "tok") -> None:
        self._token = token

    def token(self, force: bool = False) -> str:
        if self._token is None:
            from cine.auth import SessionExpired

            raise SessionExpired("no cookies")
        return self._token


class FakeResponse:
    def __init__(self, status: int = 200, payload=None, text: str | None = None) -> None:
        self.status_code = status
        self._payload = payload
        self.text = text if text is not None else (
            json.dumps(payload) if payload is not None else ""
        )
        self.content = self.text.encode()

    @property
    def ok(self) -> bool:
        return self.status_code < 400

    def json(self):
        return self._payload


class FakeHttp:
    def __init__(self, post: dict | None = None, gets: dict | None = None) -> None:
        self.post_routes = post or {}
        self.get_routes = gets or {}
        self.calls: list[tuple] = []

    def request(self, method, path, json_body=None, data=None, headers=None):
        self.calls.append((method, path, json_body, headers))
        route = self.post_routes.get(path)
        if route is None:
            for prefix, value in self.post_routes.items():
                if path.startswith(prefix):
                    route = value
                    break
        if route is None and "lock-seats" in path:
            return FakeResponse(200, {"expiresAt": "2026-12-04T12:00:00Z"})
        if route is None:
            return FakeResponse(404, {"error": "not found"})
        return route

    def get_json(self, path, **kw):
        for prefix, value in self.get_routes.items():
            if path.startswith(prefix):
                return value
        return {}


class FakeWeb:
    def __init__(self, replies: list[str]) -> None:
        self.replies = list(replies)
        self.calls: list[dict] = []

    def request(self, method, path, data=None, headers=None, **kw):
        self.calls.append({"method": method, "path": path, "data": data, "headers": headers})
        return FakeResponse(200, text=self.replies.pop(0))


def rsc(payload: dict) -> str:
    return '0:{"a":"$@1","q":"","i":false}\n1:' + json.dumps(payload) + "\n"


ORDER = {
    "ok": True,
    "order": {
        "orgId": "org-1",
        "showId": "show-1",
        "seatIds": ["D03", "D04"],
        "totalPaisa": 360000,
        "subtotalPaisa": 360000,
    },
}


class TestHelpers(unittest.TestCase):
    def test_rsc_result_reads_last_action_object(self):
        text = rsc({"ok": True, "checkoutUrl": "https://pay.example/x"})
        self.assertEqual(_rsc_result(text)["checkoutUrl"], "https://pay.example/x")

    def test_rsc_result_raises_on_garbage(self):
        with self.assertRaises(PaymentUnavailable):
            _rsc_result("<html>not an action</html>")

    def test_rsc_result_survives_bengali_decoded_as_latin1(self):
        # Star sends raw UTF-8 Bengali in ``text/x-component`` with no charset,
        # so requests can hand back the bytes decoded as Latin-1.  The 0x85 byte
        # in a Bengali codepoint becomes U+0085 (NEL), which splitlines() treats
        # as a line break and used to cut the JSON object in half.
        payload = {"ok": True, "order": {"hallNameBn": "অ্যাটমস হল ১"}}
        raw = '0:{"a":"$@1"}\n1:' + json.dumps(payload, ensure_ascii=False) + "\n"
        latin = raw.encode("utf-8").decode("latin-1")
        self.assertIn("\x85", latin)
        self.assertTrue(_rsc_result(latin)["ok"])
        self.assertTrue(_rsc_result(raw)["ok"])

    def test_action_decodes_utf8_content_not_the_latin1_text(self):
        payload = {"ok": True, "checkoutUrl": "https://pay.example/x"}
        raw = (
            '0:{"a":"$@1"}\n1:'
            + json.dumps({**payload, "order": {"hallNameBn": "অ্যাটমস"}},
                         ensure_ascii=False)
            + "\n"
        ).encode("utf-8")

        class Latin1Web:
            def request(self, method, path, data=None, headers=None, **kw):
                resp = FakeResponse(200, text="")
                resp.content = raw
                resp.text = raw.decode("latin-1")
                return resp

        booking = Booking(auth=FakeAuth(), http=FakeHttp(), web=Latin1Web())
        data = booking._action("action-id", {"showId": "show-1"})
        self.assertTrue(data["ok"])
        self.assertEqual(data["checkoutUrl"], "https://pay.example/x")

    def test_parse_dt_accepts_dotnet_fraction_and_z(self):
        parsed = _parse_dt("2026-12-04T12:01:27.4835671Z")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.tzinfo, timezone.utc)
        self.assertEqual(parsed.hour, 12)


class TestReserve(unittest.TestCase):
    def test_signed_in_detects_missing_cookies(self):
        self.assertTrue(
            Booking(auth=FakeAuth("tok"), http=FakeHttp(), web=FakeWeb([])).signed_in()
        )
        self.assertFalse(
            Booking(auth=FakeAuth(None), http=FakeHttp(), web=FakeWeb([])).signed_in()
        )

    def test_uses_inventory_lock_and_parses_expiry(self):
        http = FakeHttp(
            post={
                "/inventory/api/shows/show-1/lock-seats": FakeResponse(
                    200, {"message": "ok", "expiresAt": "2026-12-04T12:00:00Z"}
                )
            }
        )
        booking = Booking(auth=FakeAuth(), http=http, web=FakeWeb([]))
        reservation = booking.reserve(SHOW, ["D03", "D04"])
        method, path, payload, headers = http.calls[-1]
        self.assertEqual(path, "/inventory/api/shows/show-1/lock-seats")
        self.assertEqual(payload["seatIds"], ["D03", "D04"])
        self.assertIn("Authorization", headers)
        self.assertEqual(reservation.seats, ["D03", "D04"])
        self.assertTrue(reservation.raw["signed_in"])
        self.assertEqual(reservation.expires_at.hour, 12)

    def test_hold_still_works_without_cookies(self):
        http = FakeHttp(
            post={
                "/inventory/api/shows/show-1/lock-seats": FakeResponse(
                    200, {"expiresAt": "2026-12-04T12:00:00Z"}
                )
            }
        )
        booking = Booking(auth=FakeAuth(None), http=http, web=FakeWeb([]))
        reservation = booking.reserve(SHOW, ["D03"])
        self.assertFalse(reservation.raw["signed_in"])
        self.assertNotIn("Authorization", http.calls[-1][3])

    def test_extend_updates_the_expiry(self):
        http = FakeHttp(
            post={
                "/inventory/api/shows/show-1/extend-lock": FakeResponse(
                    200,
                    {
                        "extendedUntil": "2026-12-04T12:06:00Z",
                        "seatsExtended": ["D03"],
                        "failedSeats": [],
                    },
                )
            }
        )
        booking = Booking(auth=FakeAuth(), http=http, web=FakeWeb([]))
        reservation = booking.reserve(SHOW, ["D03"])
        reservation.raw.update(
            {"show_id": "show-1", "hold_expires_at": "2026-12-04T12:00:00Z"}
        )
        booking.extend(reservation)
        self.assertEqual(reservation.expires_at.minute, 6)


class TestPay(unittest.TestCase):
    def make_booking(self, phone: str = "01712345678") -> tuple[Booking, FakeWeb]:
        http = FakeHttp(
            gets={
                "/ticketing/api/payments/methods": {
                    "methods": [{"psp": "sslcommerz"}]
                },
                "/cms/api/checkout-terms/org-1": {"version": 7},
            }
        )
        web = FakeWeb(
            [
                rsc(ORDER),
                rsc(
                    {
                        "ok": True,
                        "checkoutUrl": "https://pay.sslcommerz.com/abc",
                        "txnId": "kc_123",
                        "lockTicketId": "ticket-1",
                    }
                ),
            ]
        )
        booking = Booking(auth=FakeAuth(), http=http, web=web)
        booking.phone = phone
        return booking, web

    def test_pay_returns_gateway_url_and_uses_quote_total(self):
        booking, web = self.make_booking()
        reservation = booking.reserve(SHOW, ["D03", "D04"])
        reservation.raw.update(
            {
                "show_id": "show-1",
                "hold_expires_at": "2026-12-04T12:06:00Z",
                "signed_in": True,
            }
        )
        paid = booking.pay(reservation, PaymentMethod("handoff"))
        self.assertEqual(paid.status, "pending_payment")
        self.assertEqual(paid.payment_url, "https://pay.sslcommerz.com/abc")
        self.assertEqual(paid.total, "৳3,600")
        self.assertEqual(paid.raw["txn_id"], "kc_123")

        quote_body = json.loads(web.calls[0]["data"])[0]
        pay_body = json.loads(web.calls[1]["data"])[0]
        self.assertEqual(quote_body["food"], [])
        self.assertEqual(pay_body["shownTotalPaisa"], 360000)
        self.assertEqual(pay_body["typedPhone"], "01712345678")
        self.assertEqual(pay_body["psp"], "sslcommerz")
        self.assertEqual(pay_body["termsVersion"], 7)
        self.assertEqual(
            web.calls[0]["headers"]["Next-Action"],
            ACTION_QUOTE,
        )

    def test_missing_phone_is_reported_before_payment(self):
        booking, web = self.make_booking(phone="")
        reservation = booking.reserve(SHOW, ["D03"])
        reservation.raw.update({"show_id": "show-1", "signed_in": True})
        with self.assertRaises(PaymentUnavailable) as ctx:
            booking.pay(reservation, PaymentMethod("handoff"))
        self.assertIn("phone", str(ctx.exception))
        self.assertEqual(len(web.calls), 1)  # quote only, no payment intent

    def test_saved_card_is_refused(self):
        booking, _ = self.make_booking()
        reservation = booking.reserve(SHOW, ["D03"])
        with self.assertRaises(PaymentUnavailable):
            booking.pay(reservation, PaymentMethod("saved_card"))


class TestActionDiscovery(unittest.TestCase):
    def test_maps_create_server_reference_names(self):
        quote = "a" * 40
        pay = "b" * 40
        js = (
            '(0,N.createServerReference)("'
            + quote
            + '",N.callServer,void 0,N.findSourceMapURL,"quoteDirectOrder");'
            '(0,N.createServerReference)("'
            + pay
            + '",N.callServer,void 0,N.findSourceMapURL,"startDirectPayment")'
        )
        found = server_actions_from_js(js)
        self.assertEqual(found["quoteDirectOrder"], quote)
        self.assertEqual(found["startDirectPayment"], pay)

    def test_stale_action_id_is_refreshed_and_retried_once(self):
        fresh_quote = "a" * 40
        fresh_pay = "b" * 40

        class RefreshWeb:
            def __init__(self) -> None:
                self.posts: list[str] = []

            def request(self, method, path, data=None, headers=None, **kw):
                if method == "POST" and path == "/checkout":
                    action = (headers or {}).get("Next-Action", "")
                    self.posts.append(action)
                    if action == ACTION_QUOTE:
                        return FakeResponse(409, text="Server Action unavailable")
                    if action == fresh_quote:
                        return FakeResponse(200, text=rsc(ORDER))
                    return FakeResponse(404, text="unexpected")
                if path == "/checkout":
                    return FakeResponse(
                        200, text='<script src="/_next/static/chunks/a.js"></script>'
                    )
                if path == "/_next/static/chunks/a.js":
                    return FakeResponse(
                        200,
                        text=(
                            '(0,N.createServerReference)("'
                            + fresh_quote
                            + '",N.callServer,void 0,N.findSourceMapURL,'
                            '"quoteDirectOrder");'
                            '(0,N.createServerReference)("'
                            + fresh_pay
                            + '",N.callServer,void 0,N.findSourceMapURL,'
                            '"startDirectPayment")'
                        ),
                    )
                return FakeResponse(404, text="missing")

        web = RefreshWeb()
        booking = Booking(auth=FakeAuth(), http=FakeHttp(), web=web)
        result = booking._action(ACTION_QUOTE, {"showId": "show-1"}, kind="quote")
        self.assertTrue(result["ok"])
        self.assertEqual(web.posts, [ACTION_QUOTE, fresh_quote])
        self.assertEqual(booking._action_id("quote"), fresh_quote)
        self.assertEqual(booking._action_id("pay"), fresh_pay)


if __name__ == "__main__":
    unittest.main()
