"""Template for a real cinema site - copy, fill in the TODOs, drop it in
``cine/adapters/`` and point ``cmd_watch`` at it.

Find the two endpoints you need with DevTools -> Network -> Fetch/XHR:
  1. showtimes for a movie + date
  2. seat map for one showtime id

If the site only builds seats in JavaScript, the JSON endpoint won't work from
urllib - drive a real browser (Playwright, persistent profile) and read the
same response from the page instead.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import datetime

from cine.adapters.base import Showtime
from cine.models import Row, Seat, SeatKind, SeatMap, SeatStatus

BASE = "https://example-cinema.example"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/json",
}

# Translate the site's vocabulary once, here.
STATUS_MAP = {
    "free": SeatStatus.AVAILABLE,
    "available": SeatStatus.AVAILABLE,
    "sold": SeatStatus.TAKEN,
    "reserved": SeatStatus.TAKEN,
    "broken": SeatStatus.BROKEN,
    "wheelchair": SeatStatus.WHEELCHAIR,
}


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


class CinemaSite:
    def list_showtimes(
        self, movie: str | None = None, date: str | None = None
    ) -> list[Showtime]:
        params = {"date": date} if date else {}
        data = _get(f"{BASE}/api/showtimes?{urllib.parse.urlencode(params)}")

        out: list[Showtime] = []
        for item in data["sessions"]:  # TODO: real key
            title = item["film"]["title"]  # TODO: real path
            if movie and movie.lower() not in title.lower():
                continue
            out.append(
                Showtime(
                    id=str(item["id"]),
                    movie=title,
                    hall=item["screen"]["name"],
                    starts_at=datetime.fromisoformat(item["startsAt"]),
                    format=item.get("format"),
                    url=f"{BASE}/booking/{item['id']}",
                )
            )
        return out

    def seat_map(self, showtime: Showtime) -> SeatMap:
        data = _get(f"{BASE}/api/sessions/{showtime.id}/seats")

        rows: list[Row] = []
        for row in data["rows"]:  # TODO: real shape
            seats = [
                Seat(
                    id=s["id"],
                    row=row["label"],
                    col=int(s["number"]),
                    status=STATUS_MAP.get(str(s["state"]).lower(), SeatStatus.BLOCKED),
                    kind=SeatKind(str(s.get("type", "standard")).lower()),
                )
                for s in row["seats"]
            ]
            rows.append(Row(label=row["label"], seats=seats))
        return SeatMap(rows=rows)
