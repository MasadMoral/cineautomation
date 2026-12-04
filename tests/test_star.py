"""Star Cineplex adapter mapping, using captured response shapes (no network)."""

from __future__ import annotations

import unittest
from datetime import datetime

from cine.adapters.star import Adapter, _price
from cine.adapters.base import Showtime
from cine.models import SeatKind, SeatStatus
from cine.ranking import pick_best


class FakeHttp:
    def __init__(self, routes: dict[str, object]) -> None:
        self.routes = routes

    def get_json(self, path: str, **kw):
        return self.routes[path]


MOVIES = [
    {
        "id": "m1",
        "title": {"en": "The Hunger Games: Sunrise on the Reaping", "bn": "হাঙ্গার গেমস"},
    },
    {"id": "m2", "title": {"en": "Some Other Film", "bn": "অন্য"}},
]
VENUES = [
    {
        "id": "v1",
        "name": {"en": "Centrepoint, Uttara"},
        "address": {"en": "Airport Road, Kurmitola, Dhaka"},
    }
]
HALLS = [
    {"id": "h1", "venueId": "v1", "name": {"en": "Hall 2 (Royal)"}},
    {"id": "h2", "venueId": "v1", "name": {"en": "Hall 1"}},
]
SHOWS = [
    {
        "id": "s1",
        "movieId": "m1",
        "venueId": "v1",
        "hallId": "h1",
        "date": "2026-12-04",
        "time": "19:15",
        "format": "2D",
        "language": "en",
        "status": "Selling",
        "availableSeats": 46,
        "priceRange": {"minPaisa": 180000, "maxPaisa": 180000},
    },
    {
        "id": "s2",
        "movieId": "m1",
        "venueId": "v1",
        "hallId": "h2",
        "date": "2026-12-05",
        "time": "15:00",
        "format": "2D",
        "language": "en",
        "status": "Selling",
        "availableSeats": 306,
        "priceRange": {"minPaisa": 65000, "maxPaisa": 75000},
    },
    {
        "id": "s3",
        "movieId": "m2",
        "venueId": "v1",
        "hallId": "h2",
        "date": "2026-12-04",
        "time": "11:30",
        "format": "2D",
        "language": "en",
        "status": "Selling",
        "availableSeats": 10,
        "priceRange": {"minPaisa": 65000, "maxPaisa": 65000},
    },
]

AVAILABILITY = {
    "showId": "s1",
    "totalSeats": 4,
    "availableSeats": 4,
    "bookedSeats": 0,
    "onlineSalesOpen": True,
    "salesWindowOpen": True,
    "orientation": {"reverseRowOrder": True, "reverseColumnOrder": True},
    "aisleLayout": {"aislesAreAuthoritative": True, "aisleAfterColumns": [6]},
    "seats": [
        {"seatId": "A01", "row": "A", "column": 1, "label": "A01", "status": "Available", "category": "royal", "wheelchair": False},
        {"seatId": "A02", "row": "A", "column": 2, "label": "A02", "status": "Booked", "category": "royal", "wheelchair": False},
        {"seatId": "A03", "row": "A", "column": 3, "label": "A03", "status": "Available", "category": "royal", "wheelchair": False},
        {"seatId": "B01", "row": "B", "column": 1, "label": "B01", "status": "Available", "category": "royal", "wheelchair": True},
        {"seatId": "B02", "row": "B", "column": 2, "label": "B02", "status": "Available", "category": "premium", "wheelchair": False},
        {"seatId": "B03", "row": "B", "column": 3, "label": "B03", "status": "Available", "category": "premium", "wheelchair": False},
    ],
}


def make_adapter(availability=AVAILABILITY) -> Adapter:
    routes = {
        "/catalog/api/movies": MOVIES,
        "/catalog/api/venues": VENUES,
        "/catalog/api/halls": HALLS,
        "/inventory/api/shows": SHOWS,
        "/inventory/api/shows/s1/availability": availability,
    }
    return Adapter(http=FakeHttp(routes))


class TestShowtimes(unittest.TestCase):
    def test_filters_movie_and_date_and_resolves_names(self):
        shows = make_adapter().list_showtimes(
            movie="hunger games", date="2026-12-04"
        )
        self.assertEqual(len(shows), 1)
        show = shows[0]
        self.assertEqual(show.id, "s1")
        self.assertEqual(show.movie, "The Hunger Games: Sunrise on the Reaping")
        self.assertEqual(show.hall, "Hall 2 (Royal)")
        self.assertEqual(show.venue, "Centrepoint, Uttara")
        self.assertEqual(show.price, "৳1,800")
        self.assertEqual(show.seats_left, 46)
        self.assertTrue(show.bookable)
        self.assertEqual(show.starts_at, datetime(2026, 12, 4, 19, 15))

    def test_price_range_rendering(self):
        self.assertEqual(_price({"minPaisa": 65000, "maxPaisa": 75000}), "৳650-750")
        self.assertEqual(_price({"minPaisa": 65000, "maxPaisa": 65000}), "৳650")
        self.assertIsNone(_price(None))


class TestSeatMap(unittest.TestCase):
    def test_maps_status_kind_and_wheelchair(self):
        show = Showtime(id="s1", movie="m", hall="h", starts_at=datetime.now())
        seat_map = make_adapter().seat_map(show)
        self.assertEqual([r.label for r in seat_map.rows], ["A", "B"])
        seats = {s.id: s for r in seat_map.rows for s in r.seats}
        self.assertEqual(seats["A02"].status, SeatStatus.TAKEN)
        self.assertEqual(seats["A01"].status, SeatStatus.AVAILABLE)
        self.assertEqual(seats["B01"].status, SeatStatus.WHEELCHAIR)
        self.assertEqual(seats["B02"].kind, SeatKind.PREMIUM)
        self.assertEqual(seats["A01"].kind, SeatKind.PREMIUM)  # royal -> premium
        self.assertTrue(seat_map.meta["online_sales_open"])

    def test_ranking_skips_booked_and_wheelchair_then_falls_back(self):
        show = Showtime(id="s1", movie="m", hall="h", starts_at=datetime.now())
        seat_map = make_adapter().seat_map(show)
        # A1-A2 is broken by a booked seat, B1 is a wheelchair: B2-B3 is the block.
        block = pick_best(seat_map, 2)
        self.assertIsNotNone(block)
        self.assertEqual(block.ids, ["B02", "B03"])

    def test_closed_sales_are_surfaced(self):
        availability = {**AVAILABILITY, "onlineSalesOpen": False}
        show = Showtime(id="s1", movie="m", hall="h", starts_at=datetime.now())
        seat_map = make_adapter(availability).seat_map(show)
        self.assertFalse(seat_map.meta["online_sales_open"])


if __name__ == "__main__":
    unittest.main()
