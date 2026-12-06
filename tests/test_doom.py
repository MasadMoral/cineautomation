"""Doomsday config, selection, and the anonymous-watch guard."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import doom
from cine.adapters.base import Showtime
from cine.booking import Reservation
from cine.models import Seat, SeatKind
from cine.ranking import SeatBlock
from cine.tgusers import UserStore


DOOM = "Avengers: Doomsday"


def show(
    show_id: str,
    movie: str = DOOM,
    venue: str = "Centrepoint, Uttara",
    hall: str = "Hall 2 (Royal)",
    when: datetime | None = None,
    fmt: str = "2D",
) -> Showtime:
    return Showtime(
        id=show_id,
        movie=movie,
        venue=venue,
        hall=hall,
        starts_at=when or datetime(2026, 12, 5, 19, 15),
        format=fmt,
    )


class TestConfig(unittest.TestCase):
    def test_defaults_and_phone_fallback(self):
        env = {
            "DOOM_QUANTITY": "3",
            "DOOM_PHONE": "",
            "CINE_PHONE": "01712345678",
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = doom.Config.from_env()
        self.assertEqual(cfg.movie, "")
        self.assertEqual(cfg.movie_slug, "avengers-doomsday")
        self.assertEqual(cfg.quantity, 3)
        self.assertEqual(cfg.phone, "01712345678")
        self.assertEqual(cfg.watch, False)

    def test_stale_name_env_values_are_ignored(self):
        env = {
            "DOOM_MOVIE_URL": "https://starcineplex.com/movies/resident-evil",
            "DOOM_MOVIE": "Avengers: Doomsday",
            "DOOM_VENUE_ID": "v1",
            "DOOM_VENUE": "Old Venue",
            "DOOM_HALL_ID": "h1",
            "DOOM_HALL": "Old Hall",
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = doom.Config.from_env()
        self.assertEqual(cfg.movie, "")
        self.assertEqual(cfg.movie_slug, "resident-evil")
        self.assertEqual(cfg.venue, "")
        self.assertEqual(cfg.hall, "")

    def test_movie_slug_and_pinned_show(self):
        env = {
            "DOOM_MOVIE_URL": "https://starcineplex.com/movies/avengers-doomsday",
            "DOOM_SHOW_URL": (
                "https://starcineplex.com/shows/"
                "11111111-2222-3333-4444-555555555555/seats"
            ),
            "DOOM_PIN_SHOW": "0",
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = doom.Config.from_env()
        self.assertEqual(cfg.movie_slug, "avengers-doomsday")
        self.assertEqual(cfg.movie_url, "https://starcineplex.com/movies/avengers-doomsday")
        self.assertEqual(cfg.show_id, "11111111-2222-3333-4444-555555555555")
        self.assertFalse(cfg.pinned)

        env["DOOM_PIN_SHOW"] = "1"
        with patch.dict(os.environ, env, clear=True):
            cfg = doom.Config.from_env()
        self.assertTrue(cfg.pinned)

    def test_watch_and_telegram_settings(self):
        env = {
            "DOOM_WATCH": "1",
            "DOOM_TG_TOKEN": "123:abc",
            "DOOM_TG_CHAT_ID": "-100123",
            "DOOM_TG_RESEND": "30",
            "DOOM_TG_MAX_MINUTES": "15",
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = doom.Config.from_env()
        self.assertTrue(cfg.watch)
        self.assertEqual(cfg.tg_token, "123:abc")
        self.assertEqual(cfg.tg_chat, "-100123")
        self.assertEqual(cfg.tg_resend, 30)
        self.assertEqual(cfg.tg_max_minutes, 15)

    def test_invalid_numbers_fall_back(self):
        env = {"DOOM_QUANTITY": "nope", "DOOM_INTERVAL": "0", "DOOM_TOP": "0"}
        with patch.dict(os.environ, env, clear=True):
            cfg = doom.Config.from_env()
        self.assertEqual(cfg.quantity, 2)
        self.assertEqual(cfg.interval, 0.1)
        self.assertEqual(cfg.top, 1)


class TestSelection(unittest.TestCase):
    def test_venue_hall_date_and_time_are_applied(self):
        shows = [
            show("1"),
            show(
                "2",
                venue="Bashundhara City",
                hall="Hall 1",
            ),
            show("3", movie="Hunger Games"),
            show("4", when=datetime(2026, 12, 5, 20, 30)),
            show("5", when=datetime(2026, 12, 6, 19, 15)),
        ]
        cfg = doom.Config(
            movie=DOOM,
            movie_slug="",
            venue="centrepoint",
            hall="royal",
            show_date="2026-12-05",
            show_time="19:15",
            screen_format="2D",
        )
        selected = doom.select_shows(
            shows, cfg, now=datetime(2026, 12, 4, 12, 0)
        )
        self.assertEqual([item.id for item in selected], ["1"])

    def test_not_yet_bookable_shows_are_kept(self):
        item = show("1")
        item.bookable = False
        cfg = doom.Config(venue="centrepoint", hall="royal")
        selected = doom.select_shows(
            [item], cfg, now=datetime(2026, 12, 4, 12, 0)
        )
        self.assertEqual([entry.id for entry in selected], ["1"])

    def test_past_shows_are_dropped(self):
        old = show("old", when=datetime(2026, 12, 4, 9, 0))
        new = show("new", when=datetime(2026, 12, 4, 21, 0))
        cfg = doom.Config(movie=DOOM, screen_format="2D")
        selected = doom.select_shows(
            [old, new], cfg, now=datetime(2026, 12, 4, 12, 0)
        )
        self.assertEqual([entry.id for entry in selected], ["new"])

    def test_earliest_showtime_wins_first(self):
        later = show(
            "later",
            when=datetime(2026, 12, 5, 21, 0),
        )
        earlier = show(
            "earlier",
            when=datetime(2026, 12, 5, 19, 15),
        )
        cfg = doom.Config(movie=DOOM, movie_slug="", screen_format="2D")
        selected = doom.select_shows(
            [later, earlier], cfg, now=datetime(2026, 12, 4, 12, 0)
        )
        self.assertEqual([entry.id for entry in selected], ["earlier", "later"])
        self.assertEqual(selected[0].starts_at, earlier.starts_at)

    def test_movie_slug_filters_the_doomsday_slug(self):
        cfg = doom.Config(movie_slug="avengers-doomsday", screen_format="2D")
        doomsday = show("doom")
        hunger = show("hunger", movie="Hunger Games")
        now = datetime(2026, 12, 4, 12, 0)
        self.assertEqual(
            [item.id for item in doom.select_shows([doomsday], cfg, now=now)],
            ["doom"],
        )
        title_only = doom.Config(movie="Hunger Games", movie_slug="", screen_format="2D")
        self.assertEqual(
            [
                item.id
                for item in doom.select_shows([hunger], title_only, now=now)
            ],
            ["hunger"],
        )
        self.assertEqual(doom.select_shows([doomsday], title_only, now=now), [])

    def test_default_now_is_bangladesh_time(self):
        expected = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=6)
        actual = doom._dhaka_now()
        self.assertIsNone(actual.tzinfo)
        self.assertLess(abs((actual - expected).total_seconds()), 5)

    def test_select_shows_uses_dhaka_now_when_none_is_given(self):
        shows = [
            show("past", when=datetime(2026, 12, 4, 23, 50)),
            show("future", when=datetime(2026, 12, 5, 0, 30)),
        ]
        cfg = doom.Config(movie=DOOM, movie_slug="", screen_format="2D")
        with patch("doom._dhaka_now", return_value=datetime(2026, 12, 5, 0, 5)):
            selected = doom.select_shows(shows, cfg)
        self.assertEqual([item.id for item in selected], ["future"])


class TestDiscovery(unittest.TestCase):
    def setUp(self):
        patcher = patch(
            "doom._dhaka_now", return_value=datetime(2026, 12, 4, 12, 0)
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    class FakeCatalogHttp:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def get_json(self, path: str, **kwargs):
            self.calls.append(path)
            if path == "/catalog/api/movies":
                return [
                    {
                        "id": "m1",
                        "slug": "avengers-doomsday",
                        "title": {"en": "Avengers: Doomsday"},
                    },
                    {
                        "id": "m2",
                        "slug": "resident-evil",
                        "title": {"en": "Resident Evil"},
                    },
                ]
            if path == "/catalog/api/venues":
                return [{"id": "v1", "name": {"en": "Centrepoint, Uttara"}}]
            if path == "/catalog/api/halls":
                return [
                    {
                        "id": "h1",
                        "venueId": "v1",
                        "name": {"en": "Hall 1"},
                        "tier": "Premium",
                        "capacity": 85,
                    }
                ]
            if path == "/inventory/api/shows":
                return [
                    {
                        "id": "show-2d",
                        "movieId": "m1",
                        "venueId": "v1",
                        "hallId": "h1",
                        "date": "2026-12-05",
                        "time": "19:15",
                        "format": "2D",
                        "status": "selling",
                        "availableSeats": 30,
                        "priceRange": {"minPaisa": 55000, "maxPaisa": 65000},
                        "pricing": [
                            {"category": "premium", "price": 55000},
                            {"category": "semi-recliner", "price": 65000},
                        ],
                    },
                    {
                        "id": "show-3d",
                        "movieId": "m1",
                        "venueId": "v1",
                        "hallId": "h1",
                        "date": "2026-12-05",
                        "time": "21:45",
                        "format": "3D",
                        "status": "selling",
                        "availableSeats": 30,
                        "priceRange": {"minPaisa": 55000, "maxPaisa": 65000},
                        "pricing": [{"category": "premium", "price": 55000}],
                    },
                ]
            return {}

    def _finder(self, cfg: doom.Config) -> doom.ShowFinder:
        return doom.ShowFinder(
            adapter=type(
                "A",
                (),
                {"http": self.FakeCatalogHttp()},
            )(),
            cfg=cfg,
        )

    def test_catalog_supplies_display_names(self):
        cfg = doom.Config(
            movie_slug="resident-evil",
            venue_id="v1",
            hall_id="h1",
            screen_format="2D",
        )
        finder = self._finder(cfg)
        finder.warm()
        self.assertEqual(cfg.movie, "Resident Evil")
        self.assertEqual(cfg.venue, "Centrepoint, Uttara")
        self.assertEqual(cfg.hall, "Hall 1")
        self.assertIn("Resident Evil", cfg.target)

    def test_slug_discovers_only_the_first_2d_show(self):
        finder = self._finder(
            doom.Config(
                movie_slug="avengers-doomsday",
                venue_id="v1",
                hall_id="h1",
                screen_format="2D",
                max_seat_price=800.0,
                quantity=2,
            )
        )
        finder.warm()
        found = finder.find()
        self.assertEqual([item.id for item in found], ["show-2d"])

    def test_hall_and_movie_id_filters_apply(self):
        finder = self._finder(
            doom.Config(
                movie_slug="avengers-doomsday",
                venue_id="v2",
                hall_id="h1",
                screen_format="2D",
            )
        )
        finder.warm()
        self.assertEqual(finder.find(), [])

    def test_price_cap_filters_shows(self):
        finder = self._finder(
            doom.Config(
                movie_slug="avengers-doomsday",
                venue_id="v1",
                hall_id="h1",
                screen_format="2D",
                max_seat_price=500.0,
            )
        )
        finder.warm()
        self.assertEqual(finder.find(), [])

    class FallbackHttp:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def get_json(self, path: str, **kwargs):
            self.calls.append(path)
            if path == "/catalog/api/movies":
                return [
                    {
                        "id": "m1",
                        "slug": "avengers-doomsday",
                        "title": {"en": "Avengers: Doomsday"},
                    }
                ]
            if path == "/catalog/api/venues":
                return [
                    {"id": "v1", "name": {"en": "Centrepoint, Uttara"}},
                    {"id": "v2", "name": {"en": "Bali Arcade, Chattogram"}},
                ]
            if path == "/catalog/api/halls":
                return [
                    {
                        "id": "h1",
                        "venueId": "v1",
                        "name": {"en": "Hall 1"},
                        "tier": "Premium",
                        "capacity": 85,
                    },
                    {
                        "id": "h2",
                        "venueId": "v1",
                        "name": {"en": "Hall 2"},
                        "tier": "Standard",
                        "capacity": 100,
                    },
                    {
                        "id": "h3",
                        "venueId": "v2",
                        "name": {"en": "Hall 1"},
                        "tier": "Premium",
                        "capacity": 85,
                    },
                ]
            if path == "/inventory/api/shows":
                later = "2026-12-06"
                sooner = "2026-12-05"
                return [
                    {
                        "id": "show-h1",
                        "movieId": "m1",
                        "venueId": "v1",
                        "hallId": "h1",
                        "date": later,
                        "time": "19:15",
                        "format": "2D",
                        "status": "selling",
                        "availableSeats": 30,
                        "priceRange": {"minPaisa": 55000, "maxPaisa": 65000},
                        "pricing": [{"category": "premium", "price": 55000}],
                    },
                    {
                        "id": "show-h2",
                        "movieId": "m1",
                        "venueId": "v1",
                        "hallId": "h2",
                        "date": later,
                        "time": "20:45",
                        "format": "2D",
                        "status": "selling",
                        "availableSeats": 30,
                        "priceRange": {"minPaisa": 55000, "maxPaisa": 65000},
                        "pricing": [{"category": "premium", "price": 55000}],
                    },
                    {
                        "id": "show-h3-sooner",
                        "movieId": "m1",
                        "venueId": "v2",
                        "hallId": "h3",
                        "date": sooner,
                        "time": "12:00",
                        "format": "2D",
                        "status": "selling",
                        "availableSeats": 30,
                        "priceRange": {"minPaisa": 55000, "maxPaisa": 65000},
                        "pricing": [{"category": "premium", "price": 55000}],
                    },
                ]
            return {}

    def _fallback_finder(self, cfg: doom.Config) -> doom.ShowFinder:
        return doom.ShowFinder(
            adapter=type("A", (), {"http": self.FallbackHttp()})(),
            cfg=cfg,
        )

    def test_fallback_hall_is_scanned_when_primary_has_nothing(self):
        finder = self._fallback_finder(
            doom.Config(
                movie_slug="avengers-doomsday",
                venue_id="v1",
                hall_id="h9",
                hall_fallbacks=["h2"],
                screen_format="2D",
            )
        )
        finder.warm()
        self.assertEqual([item.id for item in finder.find()], ["show-h2"])

    def test_same_day_earlier_show_is_tried_first(self):
        finder = self._fallback_finder(
            doom.Config(
                movie_slug="avengers-doomsday",
                venue_id="v1",
                hall_id="h1",
                hall_fallbacks=["h2"],
                screen_format="2D",
            )
        )
        finder.warm()
        self.assertEqual([item.id for item in finder.find()], ["show-h1", "show-h2"])

    def test_earlier_show_at_lower_priority_venue_wins(self):
        # Regression: the primary hall's next-day show used to beat a
        # lower-priority venue's show that was still on sale *sooner*.
        finder = self._fallback_finder(
            doom.Config(
                movie_slug="avengers-doomsday",
                venue_id="v1",
                hall_id="h1",
                hall_fallbacks=["1"],  # Bali Arcade (v2), hall h3
                screen_format="2D",
            )
        )
        finder.warm()
        self.assertEqual(
            [item.id for item in finder.find()],
            ["show-h3-sooner", "show-h1"],
        )

    def test_info_only_fallbacks_are_scanned_but_not_bought(self):
        finder = self._fallback_finder(
            doom.Config(
                movie_slug="avengers-doomsday",
                venue_id="v1",
                hall_id="h8",
                hall_fallback_info=["h2"],
                screen_format="2D",
            )
        )
        finder.warm()
        self.assertEqual(finder.find(), [])
        self.assertEqual(finder._info_only_hall_ids(), ["h2"])

    def test_fallback_hall_names_resolve_to_hall_ids(self):
        finder = self._fallback_finder(
            doom.Config(
                movie_slug="avengers-doomsday",
                venue_id="v1",
                hall="Hall 2",
                screen_format="2D",
            )
        )
        finder.warm()
        self.assertEqual(finder._primary_hall_id(), "h2")
        self.assertEqual([item.id for item in finder.find()], ["show-h2"])

    def test_fallback_hall_numbers_resolve_to_venues(self):
        finder = self._fallback_finder(
            doom.Config(
                movie_slug="avengers-doomsday",
                venue_id="v1",
                hall_id="h1",
                hall_fallbacks=["1"],
                screen_format="2D",
            )
        )
        finder.warm()
        # Venue numbers use the same name-sorted order as --halls, so "1" is
        # Bali Arcade (v2) here, not the primary Centrepoint venue.
        self.assertEqual(finder._resolve_venue_id("1"), "v2")
        self.assertEqual(finder._resolve_venue_id("2"), "v1")
        self.assertEqual(finder._ordered_hall_ids(), ["h1", "h3"])

    def test_scan_summary_lists_venues_in_priority_order(self):
        finder = self._fallback_finder(
            doom.Config(
                movie_slug="avengers-doomsday",
                venue_id="v1",
                hall_id="h1",
                hall_fallbacks=["1"],
                screen_format="2D",
            )
        )
        finder.warm()
        self.assertEqual(
            finder.scan_summary(),
            "Centrepoint, Uttara, Bali Arcade, Chattogram",
        )


class TestBlockFilters(unittest.TestCase):
    def _show(self) -> Showtime:
        return Showtime(
            id="show-x",
            movie=DOOM,
            hall="Hall 1",
            starts_at=datetime(2026, 12, 5, 19, 15),
            pricing=[
                {"category": "standard", "price": 55000},
                {"category": "premium", "price": 55000},
                {"category": "semi-recliner", "price": 65000},
            ],
        )

    def test_recliner_blocks_are_dropped_by_default(self):
        standard = SeatBlock(
            seats=[Seat(id="A1", row="A", col=1, kind=SeatKind.STANDARD)],
            score=0.1,
        )
        recliner = SeatBlock(
            seats=[Seat(id="E1", row="E", col=1, kind=SeatKind.RECLINER)],
            score=0.05,
        )
        kept = doom._filter_blocks(self._show(), [standard, recliner], doom.Config())
        self.assertEqual([block.ids for block in kept], [["A1"]])

    def test_price_cap_drops_overpriced_blocks(self):
        premium = SeatBlock(
            seats=[Seat(id="A2", row="A", col=2, kind=SeatKind.PREMIUM)],
            score=0.1,
        )
        recliner = SeatBlock(
            seats=[Seat(id="E1", row="E", col=1, kind=SeatKind.RECLINER)],
            score=0.05,
        )
        cfg = doom.Config(max_seat_price=600.0, allow_recliner=True)
        kept = doom._filter_blocks(self._show(), [premium, recliner], cfg)
        self.assertEqual([block.ids for block in kept], [["A2"]])

    def test_prefer_standard_before_premium(self):
        premium = SeatBlock(
            seats=[Seat(id="A2", row="A", col=2, kind=SeatKind.PREMIUM)],
            score=0.9,
        )
        standard = SeatBlock(
            seats=[Seat(id="A1", row="A", col=1, kind=SeatKind.STANDARD)],
            score=0.2,
        )
        cfg = doom.Config()
        kept = doom._filter_blocks(self._show(), [premium, standard], cfg)
        self.assertEqual([block.ids for block in kept], [["A1"], ["A2"]])


class TestDirectShow(unittest.TestCase):
    def test_show_id_uses_env_date_time(self):
        cfg = doom.Config(
            show_id="abc",
            venue="Centrepoint",
            hall="Royal",
            show_date="2026-12-05",
            show_time="19:15",
        )
        item = doom.showtime_from_config(cfg)
        self.assertEqual(item.id, "abc")
        self.assertEqual(item.starts_at, datetime(2026, 12, 5, 19, 15))
        self.assertTrue(item.url.endswith("/shows/abc/seats"))


class TestPhone(unittest.TestCase):
    def test_bangladeshi_numbers(self):
        self.assertEqual(doom.normalize_phone("+880 1712-345678"), "01712345678")
        self.assertEqual(doom.normalize_phone("01712345678"), "01712345678")
        self.assertEqual(doom.normalize_phone("1712345678"), "01712345678")
        self.assertIsNone(doom.normalize_phone("12345"))


class FakeAuth:
    def __init__(self) -> None:
        self.calls = 0
        self._token = "tok"

    def token(self, force: bool = False) -> str:
        self.calls += 1
        return self._token


class _StubFinder:
    """Minimal ShowFinder stand-in so /released replies can be tested."""

    def __init__(self, found: list | None = None) -> None:
        self._found = found or []
        self.calls = 0

    def find(self) -> list:
        self.calls += 1
        return self._found


class FakeHttp:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def get_json(self, path: str, **kwargs):
        self.calls.append(path)
        if "checkout-terms" in path:
            return {"version": 2}
        if "payments/methods" in path:
            return {"methods": [{"psp": "sslcommerz"}]}
        return {}


class TestAnonymousWatch(unittest.TestCase):
    def test_public_warmup_never_touches_the_account(self):
        auth = FakeAuth()
        http = FakeHttp()
        booking = doom.FastBooking(
            psp="sslcommerz", org_id="org-1", auth=auth, http=http, web=object()
        )
        booking.warm_public()
        self.assertEqual(auth.calls, 0)

        booking.ensure_auth()
        self.assertEqual(auth.calls, 1)
        booking.ensure_auth()
        self.assertEqual(auth.calls, 1)

        booking.forget_auth()
        self.assertFalse(booking._authed)

    def test_payment_message_contains_link_and_ok_hint(self):
        item = show("show-1")
        seat_a = Seat(id="D05", row="D", col=5)
        seat_b = Seat(id="D06", row="D", col=6)
        block = SeatBlock(seats=[seat_a, seat_b], score=0.0)
        reservation = Reservation(
            order_id="order-1",
            seats=["D05", "D06"],
            total="৳3,600",
            expires_at=datetime(2026, 12, 4, 12, 6, tzinfo=timezone.utc),
            payment_url="https://pay.example/abc",
        )
        hit = doom.Hit(item, block, reservation)
        text = doom._payment_text(hit, reservation, "SEATS HELD")
        self.assertIn("https://pay.example/abc", text)
        self.assertIn("D05,D06", text)
        self.assertIn("/ok", text)

    def test_watcher_status_text(self):
        item = show("show-1")
        reservation = Reservation(
            order_id="order-1",
            seats=["D05"],
            status="held",
        )
        hit = doom.Hit(item, SeatBlock(seats=[Seat(id="D05", row="D", col=5)], score=0.0), reservation)
        text = doom._watcher_status(doom.Config(), hit)
        self.assertIn("MOVIE WATCHER STATUS", text)
        self.assertIn("holding", text)
        self.assertIn("order-1", text)
        self.assertIn("D05", text)
        self.assertIn("waiting", doom._watcher_status(doom.Config()))

    def test_released_text_when_still_waiting(self):
        finder = _StubFinder()
        text = doom._released_text(doom.Config(), finder)
        self.assertIn("not released yet", text)
        self.assertIn("waiting", text)

    def test_released_text_when_found(self):
        finder = _StubFinder(found=[show("show-1")])
        text = doom._released_text(doom.Config(), finder)
        self.assertIn("RELEASED", text)
        self.assertIn("Avengers: Doomsday", text)

    def test_released_text_survives_finder_errors(self):
        class Boom:
            def find(self) -> list:
                raise RuntimeError("boom")

        text = doom._released_text(doom.Config(), Boom())
        self.assertIn("failed", text)


class TestWatchLoopDrain(unittest.TestCase):
    class StaleCommandBot:
        """Simulates old queued commands surviving a failed startup drain."""

        def __init__(self) -> None:
            self.queue = ["/force"]
            self.drain_calls = 0
            self.wait_calls = 0
            self.sent: list[str] = []

        def drain(self) -> None:
            self.drain_calls += 1
            if self.drain_calls == 1:
                raise doom.TelegramError("getUpdates: network error")
            self.queue.clear()

        def next_message(self, timeout):
            self.wait_calls += 1
            if not self.queue:
                return None
            return doom.Message(
                command=self.queue.pop(0),
                args=[],
                text="",
                chat_id="12345",
                user_id="12345",
            )

        def send(self, text: str, chat_id: str | None = None) -> None:
            self.sent.append(text)

    def test_drain_failure_keeps_running_and_discards_stale_commands(self):
        bot = self.StaleCommandBot()
        cfg = doom.Config(max_wait=0.05, tg_start=False, jitter=0)
        with patch("doom._force_buy") as force_buy, patch("doom.time.sleep"):
            result = doom.watch_loop(None, None, None, cfg, bot)
        self.assertEqual(result, 1)  # timed out; the watcher did not crash
        force_buy.assert_not_called()
        self.assertGreaterEqual(bot.drain_calls, 2)
        self.assertGreaterEqual(bot.wait_calls, 1)
        self.assertEqual(bot.queue, [])


class TestTelegramCommands(unittest.TestCase):
    class FakeBot:
        def __init__(self) -> None:
            self.sent: list[tuple[str | None, str]] = []
            self.saved = 0

        def send(self, text: str, chat_id: str | None = None) -> None:
            self.sent.append((chat_id, text))

        def save_offset(self) -> None:
            self.saved += 1

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = UserStore(
            Path(self.tmp.name) / "tg_users.json", owner="1"
        )
        self.bot = self.FakeBot()
        self.cfg = doom.Config(tg_chat="1", tg_owner="1", arm=True)

    def message(self, user_id: str, text: str) -> doom.Message:
        parts = text.split()
        return doom.Message(
            command=parts[0].split("@", 1)[0].lower(),
            args=parts[1:],
            text=text,
            chat_id=user_id,
            user_id=user_id,
        )

    def handle(self, user_id: str, text: str, **kwargs):
        return doom._handle_command(
            self.message(user_id, text),
            self.cfg,
            self.bot,
            self.store,
            **kwargs,
        )

    def last_reply(self) -> str:
        return self.bot.sent[-1][1]

    def test_unauthorised_user_is_told_their_id(self):
        action = self.handle("999", "/status")
        self.assertIsNone(action)
        self.assertIn("Not authorised", self.last_reply())
        self.assertIn("999", self.last_reply())
        self.assertIn("/add 999", self.last_reply())

    def test_owner_can_add_and_remove_users(self):
        self.assertIsNone(self.handle("1", "/add 222"))
        self.assertIn("added: 222", self.last_reply())
        self.assertTrue(self.store.allows("222"))
        self.handle("222", "/whoami")
        self.assertIn("id: 222", self.last_reply())
        self.assertIn("authorised user", self.last_reply())
        self.handle("1", "/remove 222")
        self.assertFalse(self.store.allows("222"))

    def test_added_user_cannot_add_others_or_stop(self):
        self.store.add("222")
        self.handle("222", "/add 333")
        self.assertIn("owner-only", self.last_reply())
        self.assertFalse(self.store.allows("333"))
        self.assertIsNone(self.handle("222", "/stop"))
        self.assertIn("owner-only", self.last_reply())

    def test_pause_and_resume_flip_the_runtime_flag(self):
        self.handle("1", "/pause")
        self.assertTrue(self.cfg.paused)
        self.assertIn("Paused", self.last_reply())
        self.handle("1", "/resume")
        self.assertFalse(self.cfg.paused)
        self.assertIn("Resumed", self.last_reply())

    def test_cancel_releases_and_pauses(self):
        action = self.handle("1", "/cancel")
        self.assertEqual(action, "cancel")
        self.assertTrue(self.cfg.paused)

    def test_stop_and_reboot_are_actions(self):
        self.assertEqual(self.handle("1", "/stop"), "stop")
        self.assertEqual(self.handle("1", "/reboot"), "reboot")

    def test_plain_text_aliases_work(self):
        self.assertIsNone(self.handle("1", "status"))
        self.assertIn("MOVIE WATCHER STATUS", self.last_reply())

    def test_link_without_a_hold(self):
        self.handle("1", "/link")
        self.assertIn("Nothing is held", self.last_reply())

    def test_unknown_command_mentions_help(self):
        self.handle("1", "/nonsense")
        self.assertIn("/help", self.last_reply())

    def test_hold_notice_reaches_the_owner_and_added_users(self):
        self.store.add("222")
        self.assertEqual(doom._tg_targets(self.cfg, self.store), ["1", "222"])
        doom._tg_broadcast(self.bot, self.cfg, self.store, "seats held")
        self.assertEqual(
            self.bot.sent,
            [("1", "seats held"), ("222", "seats held")],
        )

    def test_reboot_env_drops_stale_config_but_keeps_the_rest(self):
        env = doom._clean_env(
            {
                "PATH": "/bin",
                "DOOM_ARM": "1",
                "CINE_PHONE": "x",
                "TELEGRAM_BOT_TOKEN": "secret",
                "HOME": "/home/me",
            }
        )
        self.assertEqual(env, {"PATH": "/bin", "HOME": "/home/me"})

    def test_reboot_saves_the_offset_and_execs_with_clean_env(self):
        with patch("doom.os.execve") as execve, patch("doom.sys.argv", ["doom.py"]):
            doom._reboot(self.bot)
        self.assertEqual(self.bot.saved, 1)
        execve.assert_called_once()
        argv = execve.call_args.args[1]
        self.assertTrue(argv[0].endswith("python3") or "python" in argv[0])
        self.assertTrue(argv[1].endswith("doom.py"))
        self.assertNotIn("DOOM_ARM", execve.call_args.args[2])


class TestEnvLoading(unittest.TestCase):
    def test_shell_wins_over_dotenv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                'DOOM_QUANTITY=4\nDOOM_MOVIE="Doomsday"\n'
                "export DOOM_TOP=7\n"
            )
            with patch.dict(os.environ, {"DOOM_QUANTITY": "9"}, clear=True):
                doom.load_dotenv(path)
                self.assertEqual(os.environ["DOOM_QUANTITY"], "9")
                self.assertEqual(os.environ["DOOM_MOVIE"], "Doomsday")
                self.assertEqual(os.environ["DOOM_TOP"], "7")


if __name__ == "__main__":
    unittest.main()
