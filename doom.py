#!/usr/bin/env python3
"""Doomsday-only fast buyer for Star Cineplex.

Configure once in ``.env``, then run ``python3 doom.py``.  Unlike the normal
TUI, this never asks you to pick a movie, branch, or hall: it reads those from
the environment and goes straight to the best available block for the selected
show.

When ``DOOM_SHOW_ID`` is set the hot path is deliberately tiny:

    availability -> lock-seats -> extend-lock -> quote -> start payment

The result is an SSLCommerz URL.  Card details, OTP, and 3-D Secure stay in the
browser; nothing here ever sees card data.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import random
import re
import subprocess
import sys
import time
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

from cine.adapters.base import Showtime  # noqa: E402
from cine.adapters.star import Adapter, Booking, CheckoutUnavailable, _price  # noqa: E402
from cine.auth import SessionExpired  # noqa: E402
from cine.booking import PaymentMethod, PaymentUnavailable, Reservation  # noqa: E402
from cine.envfile import read_env, remove_keys, set_values  # noqa: E402
from cine.models import SeatKind, SeatMap  # noqa: E402
from cine.notify import notify  # noqa: E402
from cine.ranking import RankingConfig, SeatBlock, pick_best_blocks  # noqa: E402
from cine.telegram import Message, TelegramBot, TelegramError  # noqa: E402
from cine.tgusers import UserStore, normalize_id  # noqa: E402

WEB = "https://starcineplex.com"
DEFAULT_ORG = "0ab00001-0000-0000-0000-000000000001"
VERSION = "1.0"
HALLS_FILE = REPO / "doom_halls.json"
TG_USERS_FILE = REPO / "tg_users.json"
TG_OFFSET_FILE = REPO / ".tg_offset"
_SHOW_ID_RE = re.compile(r"/shows/([0-9a-fA-F-]{36})")
_MOVIE_SLUG_RE = re.compile(r"/movies/([a-z0-9][a-z0-9-]*)", re.IGNORECASE)
DEFAULT_MOVIE_SLUG = "avengers-doomsday"
DEFAULT_MOVIE_URL = f"{WEB}/movies/{DEFAULT_MOVIE_SLUG}"


def show_id_from_url(value: str) -> str:
    """Pull a show id out of ``/shows/<id>/seats`` or return an empty string."""
    match = _SHOW_ID_RE.search(value or "")
    return match.group(1) if match else ""


def movie_slug_from_url(value: str) -> str:
    """Pull the stable movie slug out of ``/movies/<slug>``."""
    match = _MOVIE_SLUG_RE.search(value or "")
    return match.group(1).lower() if match else ""


def normalize_format(value: str | None) -> str:
    raw = (value or "").replace(" ", "").upper()
    return raw


def format_price(paisa: int | float | None) -> str:
    if paisa is None:
        return ""
    return f"৳{paisa / 100:,.0f}"


DHAKA_TZ = timezone(timedelta(hours=6))


def _dhaka_now() -> datetime:
    """Current Bangladesh time, kept naive to match Star's show timestamps."""
    return datetime.now(DHAKA_TZ).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------
def load_dotenv(path: str | Path | None = None) -> Path | None:
    """Load ``KEY=VALUE`` pairs from a .env file without overriding the shell."""
    target = Path(
        path or os.environ.get("DOOM_ENV_FILE") or (REPO / ".env")
    ).expanduser()
    if not target.exists():
        return None

    for raw in target.read_text(errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        # The shell wins, so `DOOM_QUANTITY=4 python3 doom.py` overrides .env.
        os.environ.setdefault(key, value)
    return target


def _env(*names: str, default: str = "") -> str:
    for name in names:
        value = os.environ.get(name)
        if value is not None and value.strip():
            return value.strip()
    return default


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "y", "on"}


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    try:
        return float(raw)
    except ValueError:
        return default


@dataclass
class Config:
    movie: str = ""
    movie_url: str = DEFAULT_MOVIE_URL
    movie_slug: str = DEFAULT_MOVIE_SLUG
    show_id: str = ""
    show_url: str = ""
    pin_show: bool = False
    venue: str = ""
    venue_id: str = ""
    hall: str = ""
    hall_id: str = ""
    hall_fallbacks: list[str] = field(default_factory=list)
    hall_fallback_info: list[str] = field(default_factory=list)
    screen_format: str = "2D"
    max_seat_price: float = 800.0
    allow_recliner: bool = False
    show_date: str = ""
    show_time: str = ""
    quantity: int = 2
    phone: str = ""
    cookies: str = ""
    interval: float = 1.0
    top: int = 5
    ideal_row_ratio: float = 0.65
    min_row_ratio: float = 0.0
    max_row_ratio: float = 1.0
    wheelchair: bool = False
    uniform_kind: bool = True
    extend: bool = True
    arm: bool = False
    accept_terms: bool = False
    open_browser: bool = True
    pay_wait: int = 0
    pay_poll: int = 5
    max_wait: float = 0.0
    psp: str = "sslcommerz"
    org_id: str = DEFAULT_ORG
    # watcher / Telegram
    watch: bool = False
    tg_token: str = ""
    tg_chat: str = ""
    tg_owner: str = ""
    tg_resend: float = 60.0
    tg_poll: float = 2.0
    tg_start: bool = True
    tg_max_minutes: float = 0.0
    extend_before: float = 45.0
    status_poll: float = 30.0
    jitter: float = 0.2
    # Runtime-only: set by /pause or /cancel, never read from .env.
    paused: bool = False

    @property
    def pinned(self) -> bool:
        """True only when a show id is explicitly pinned.

        A stale ``DOOM_SHOW_ID`` must never override discovery by itself: show
        ids do not exist until Star publishes showtimes, which is exactly the
        moment the watcher is waiting for.
        """
        return bool(self.pin_show and self.show_id)

    @property
    def target(self) -> str:
        if self.pinned:
            return f"show {self.show_id} (pinned)"
        movie = self.movie or self.movie_slug or "movie"
        venue = self.venue or self.venue_id or "*"
        hall = self.hall or self.hall_id or "*"
        return (
            f"{movie} · venue {venue} · hall {hall} · "
            f"{self.screen_format} · {self.quantity} seat(s)"
        )

    @classmethod
    def from_env(cls) -> "Config":
        movie_url = _env("DOOM_MOVIE_URL", default=DEFAULT_MOVIE_URL)
        # The movie URL is authoritative; the slug env value is only a fallback.
        movie_slug = (
            movie_slug_from_url(movie_url)
            or _env("DOOM_MOVIE_SLUG")
            or DEFAULT_MOVIE_SLUG
        )
        show_url = _env("DOOM_SHOW_URL")
        show_id = _env("DOOM_SHOW_ID") or show_id_from_url(show_url)
        venue_id = _env("DOOM_VENUE_ID")
        hall_id = _env("DOOM_HALL_ID")
        return cls(
            # Titles/names are never read from .env: the movie comes from the
            # URL slug (then the Star catalog) and venue/hall names from the
            # catalog.  Name env values are only kept as a legacy selector when
            # no id is configured.
            movie="",
            movie_url=movie_url or f"{WEB}/movies/{movie_slug}",
            movie_slug=movie_slug,
            show_id=show_id,
            show_url=show_url,
            pin_show=_env_bool("DOOM_PIN_SHOW", False),
            venue=_env("DOOM_VENUE") if not venue_id else "",
            venue_id=venue_id,
            hall=_env("DOOM_HALL") if not hall_id else "",
            hall_id=hall_id,
            hall_fallbacks=[
                item.strip()
                for item in _env("DOOM_HALL_FALLBACKS").split(",")
                if item.strip()
            ],
            hall_fallback_info=[
                item.strip()
                for item in _env("DOOM_HALL_FALLBACK_INFO").split(",")
                if item.strip()
            ],
            screen_format=normalize_format(_env("DOOM_FORMAT", default="2D"))
            or "2D",
            max_seat_price=max(0.0, _env_float("DOOM_MAX_SEAT_PRICE", 800.0)),
            allow_recliner=_env_bool("DOOM_ALLOW_RECLINER", False),
            show_date=_env("DOOM_DATE"),
            show_time=_env("DOOM_TIME"),
            quantity=max(1, _env_int("DOOM_QUANTITY", 2)),
            phone=_env("DOOM_PHONE", "CINE_PHONE"),
            cookies=_env("DOOM_COOKIES", "CINE_COOKIE_FILE"),
            interval=max(0.1, _env_float("DOOM_INTERVAL", 1.0)),
            top=max(1, _env_int("DOOM_TOP", 5)),
            ideal_row_ratio=_env_float("DOOM_IDEAL", 0.65),
            min_row_ratio=_env_float("DOOM_MIN_ROW", 0.0),
            max_row_ratio=_env_float("DOOM_MAX_ROW", 1.0),
            wheelchair=_env_bool("DOOM_WHEELCHAIR", False),
            uniform_kind=_env_bool("DOOM_UNIFORM_KIND", True),
            extend=_env_bool("DOOM_EXTEND", True),
            arm=_env_bool("DOOM_ARM", False),
            accept_terms=_env_bool("DOOM_ACCEPT_TERMS", False),
            open_browser=_env_bool("DOOM_OPEN_BROWSER", True),
            pay_wait=max(0, _env_int("DOOM_PAY_WAIT", 0)),
            pay_poll=max(1, _env_int("DOOM_POLL", 5)),
            max_wait=max(0.0, _env_float("DOOM_MAX_WAIT", 0.0)),
            psp=_env("DOOM_PSP", default="sslcommerz") or "sslcommerz",
            org_id=_env("DOOM_ORG_ID", default=DEFAULT_ORG) or DEFAULT_ORG,
            watch=_env_bool("DOOM_WATCH", False),
            tg_token=_env("DOOM_TG_TOKEN", "TELEGRAM_BOT_TOKEN"),
            tg_chat=_env("DOOM_TG_CHAT_ID", "TELEGRAM_CHAT_ID"),
            tg_owner=(
                _env("DOOM_TG_OWNER")
                or _env("DOOM_TG_CHAT_ID", "TELEGRAM_CHAT_ID")
            ),
            tg_resend=max(5.0, _env_float("DOOM_TG_RESEND", 60.0)),
            tg_poll=max(0.5, _env_float("DOOM_TG_POLL", 2.0)),
            tg_start=_env_bool("DOOM_TG_START", True),
            tg_max_minutes=max(0.0, _env_float("DOOM_TG_MAX_MINUTES", 0.0)),
            extend_before=max(5.0, _env_float("DOOM_EXTEND_BEFORE", 45.0)),
            status_poll=max(5.0, _env_float("DOOM_STATUS_POLL", 30.0)),
            jitter=min(0.45, max(0.0, _env_float("DOOM_JITTER", 0.2))),
        )

    def ranking(self) -> RankingConfig:
        return RankingConfig(
            ideal_row_ratio=self.ideal_row_ratio,
            min_row_ratio=self.min_row_ratio,
            max_row_ratio=self.max_row_ratio,
            allow_wheelchair=self.wheelchair,
            require_uniform_kind=self.uniform_kind,
        )


def normalize_phone(value: str) -> str | None:
    """Return a Star-friendly 01XXXXXXXXX number, or None if it is not one."""
    digits = re.sub(r"\D", "", value or "")
    if digits.startswith("880"):
        digits = "0" + digits[3:]
    elif len(digits) == 10 and digits.startswith("1"):
        digits = "0" + digits
    if re.fullmatch(r"01[3-9]\d{8}", digits):
        return digits
    return None


# ---------------------------------------------------------------------------
# show discovery
# ---------------------------------------------------------------------------
class ShowFinder:
    """Resolve the stable movie slug to a show, without needing a show id.

    ``/inventory/api/shows`` appears the moment Star opens a showtime, while
    ``/catalog/api/movies`` already has the upcoming movie.  The watcher can
    therefore poll by slug + venue/hall ids and only learn the show id when the
    first matching 2D show exists.

    The catalog maps are only refreshed when a show references an unknown
    movie/venue/hall id, so a 1-second poll does not re-download the catalogs.
    """

    def __init__(self, adapter: Adapter, cfg: Config) -> None:
        self.http = adapter.http
        self.cfg = cfg
        self._movies: dict[str, dict] | None = None
        self._venues: dict[str, dict] | None = None
        self._halls: dict[str, dict] | None = None

    def warm(self) -> None:
        self._ensure([])

    def _fetch_catalog(self, path: str) -> dict[str, dict]:
        return {item["id"]: item for item in self.http.get_json(path)}

    def _ensure(self, raw: list[dict]) -> None:
        if self._movies is None or any(
            item.get("movieId") not in self._movies for item in raw
        ):
            self._movies = self._fetch_catalog("/catalog/api/movies")
        if self._venues is None or any(
            item.get("venueId") not in self._venues for item in raw
        ):
            self._venues = self._fetch_catalog("/catalog/api/venues")
        if self._halls is None or any(
            item.get("hallId") not in self._halls for item in raw
        ):
            self._halls = self._fetch_catalog("/catalog/api/halls")
        self._apply_catalog_names()

    def _apply_catalog_names(self) -> None:
        """Fill display names from the Star catalog, never from stale .env text.

        The movie is resolved by the URL slug and the venue/hall by their ids
        from ``--halls``, so changing ``DOOM_MOVIE_URL`` changes every label.
        """
        if not self.cfg.movie:
            slug = (self.cfg.movie_slug or "").strip().lower()
            if slug:
                for movie in (self._movies or {}).values():
                    if (movie.get("slug") or "").lower() == slug:
                        self.cfg.movie = (
                            (movie.get("title") or {}).get("en") or ""
                        ).strip()
                        break
        if not self.cfg.venue and self.cfg.venue_id:
            venue = (self._venues or {}).get(self.cfg.venue_id) or {}
            self.cfg.venue = ((venue.get("name") or {}).get("en") or "").strip()
        if not self.cfg.hall and self.cfg.hall_id:
            hall = (self._halls or {}).get(self.cfg.hall_id) or {}
            self.cfg.hall = ((hall.get("name") or {}).get("en") or "").strip()

    def _movie_ids(self) -> set[str]:
        """Resolve slug first, then title.  Empty means "not published yet"."""
        movies = self._movies or {}
        slug = (self.cfg.movie_slug or "").strip().lower()
        if slug:
            ids = {
                movie_id
                for movie_id, movie in movies.items()
                if (movie.get("slug") or "").lower() == slug
            }
            if ids:
                return ids
        title = (self.cfg.movie or "").strip().lower()
        if title:
            return {
                movie_id
                for movie_id, movie in movies.items()
                if title
                in ((movie.get("title") or {}).get("en") or "").lower()
            }
        return set()

    def _primary_hall_id(self) -> str:
        primary = (self.cfg.hall_id or "").strip()
        if not primary and (self.cfg.hall or "").strip():
            primary = self._resolve_hall_id(self.cfg.hall) or ""
        return primary

    def _resolve_hall_id(self, token: str) -> str:
        """Resolve a hall name or hall id to a hall id via the hall catalog."""
        key = (token or "").strip().lower()
        if not key:
            return ""
        halls = self._halls or {}
        for hall_id, hall in halls.items():
            name = ((hall.get("name") or {}).get("en") or "").strip().lower()
            if key == (hall_id or "").lower() or key == name:
                return hall_id
        return ""

    def _resolve_venue_id(self, token: str) -> str:
        """Resolve a venue number (from the --halls list), id, or name."""
        key = (token or "").strip().lower()
        if not key:
            return ""
        if key.isdigit():
            number = int(key)
            # Same numbering as --halls: venues sorted by name.
            venues = _sorted_venues(list((self._venues or {}).values()))
            if 1 <= number <= len(venues):
                return venues[number - 1]["id"]
            return ""
        for venue_id, venue in (self._venues or {}).items():
            if key == (venue_id or "").lower() or key == (
                venue.get("name") or {}
            ).get("en", "").lower():
                return venue_id
        return ""

    def _fallback_hall_ids(self, token: str) -> list[str]:
        """Halls for one fallback token: a hall name/id, or every hall of a
        numbered venue (the --halls numbering)."""
        key = (token or "").strip().lower()
        if not key:
            return []
        if key.isdigit():
            venue_id = self._resolve_venue_id(key)
            if not venue_id:
                return []
            return [
                hall_id
                for hall_id, hall in (self._halls or {}).items()
                if hall.get("venueId") == venue_id
            ]
        resolved = self._resolve_hall_id(key)
        return [resolved] if resolved else []

    def _ordered_hall_ids(self) -> list[str]:
        """Primary hall first, then buy fallbacks in priority order.

        Entries of ``DOOM_HALL_FALLBACKS`` are tried in the order written, so a
        short list means ``DOOM_HALL_FALLBACKS=HALL_B,HALL_C`` tries B first and
        only moves to C when B has no lockable block.  An empty result means "no
        hall selected" and every hall stays eligible (legacy behaviour).
        """
        ordered: list[str] = []
        primary = self._primary_hall_id()
        if primary:
            ordered.append(primary)
        for token in self.cfg.hall_fallbacks:
            for hall_id in self._fallback_hall_ids(token):
                if hall_id and hall_id not in ordered:
                    ordered.append(hall_id)
        return ordered

    def _info_only_hall_ids(self) -> list[str]:
        """Halls from ``DOOM_HALL_FALLBACK_INFO``: scan, but never auto-buy."""
        out: list[str] = []
        for token in self.cfg.hall_fallback_info:
            for hall_id in self._fallback_hall_ids(token):
                if hall_id and hall_id not in out:
                    out.append(hall_id)
        return out

    def scan_summary(self) -> str:
        """Venue names in buy-priority order, deduplicated for status lines."""
        names: list[str] = []
        for hall_id in self._ordered_hall_ids():
            hall = (self._halls or {}).get(hall_id) or {}
            venue = (self._venues or {}).get(hall.get("venueId")) or {}
            name = ((venue.get("name") or {}).get("en") or "").strip()
            if name and name not in names:
                names.append(name)
        if not names:
            return "all halls"
        if len(names) > 6:
            return ", ".join(names[:6]) + f" +{len(names) - 6} more"
        return ", ".join(names)

    def _shows_for_hall(
        self, raw: list[dict], movie_ids: set[str], hall_id: str, now: datetime
    ) -> list[Showtime]:
        """Showtimes for one candidate hall, honouring the .env selection."""
        out: list[Showtime] = []
        primary = self._primary_hall_id()
        for item in raw:
            if movie_ids and item.get("movieId") not in movie_ids:
                continue
            if hall_id and item.get("hallId") != hall_id:
                continue
            if (
                hall_id
                and hall_id == primary
                and self.cfg.venue_id
                and item.get("venueId") != self.cfg.venue_id
            ):
                continue

            screen_format = normalize_format(item.get("format"))
            if self.cfg.screen_format and screen_format != self.cfg.screen_format:
                continue

            price_range = item.get("priceRange") or {}
            low = price_range.get("minPaisa")
            if (
                self.cfg.max_seat_price > 0
                and low is not None
                and low > self.cfg.max_seat_price * 100
            ):
                continue

            try:
                starts_at = datetime.fromisoformat(f"{item['date']}T{item['time']}")
            except (KeyError, ValueError):
                continue
            available = item.get("availableSeats") or 0
            status = str(item.get("status", "")).lower()
            movie = (self._movies or {}).get(item.get("movieId"), {})
            venue = (self._venues or {}).get(item.get("venueId"), {})
            hall = (self._halls or {}).get(item.get("hallId"), {})
            out.append(
                Showtime(
                    id=item["id"],
                    movie=((movie.get("title") or {}).get("en") or ""),
                    hall=((hall.get("name") or {}).get("en") or ""),
                    venue=((venue.get("name") or {}).get("en") or ""),
                    starts_at=starts_at,
                    format=screen_format or None,
                    language=(item.get("language") or "").upper() or None,
                    url=f"{WEB}/shows/{item['id']}/seats",
                    seats_left=available,
                    price=_price(item.get("priceRange")),
                    bookable=status in {"selling", "onsale", "on_sale"}
                    and available > 0,
                    pricing=item.get("pricing"),
                )
            )
        return select_shows(
            out,
            self.cfg,
            now=now,
            # Name filters apply to the primary hall only; fallback halls are
            # already constrained by their id and must not be filtered by the
            # primary venue/hall names.
            venue=(self.cfg.venue if hall_id == primary else ""),
            hall=(self.cfg.hall if hall_id == primary else ""),
        )

    def find(self) -> list[Showtime]:
        raw = self.http.get_json("/inventory/api/shows")
        self._ensure(raw)
        movie_ids = self._movie_ids()
        if (self.cfg.movie_slug or self.cfg.movie) and not movie_ids:
            # The catalog does not list the movie yet; keep waiting rather than
            # matching every show in the inventory.
            return []

        now = _dhaka_now()
        shows: list[tuple[Showtime, int]] = []
        for rank, hall_id in enumerate(self._ordered_hall_ids()):
            for show in self._shows_for_hall(raw, movie_ids, hall_id, now):
                shows.append((show, rank))
        # First day, first show: the earliest showtime wins across every
        # buy-priority hall.  Venue/hall priority only breaks exact ties, so a
        # lower-priority venue on Saturday beats a higher-priority venue on
        # Sunday.  (Previously hall priority came first, which bought a next-day
        # show at a fallback venue while an earlier show was still on sale.)
        shows.sort(key=lambda item: (item[0].starts_at, item[1]))
        return [show for show, _rank in shows]


def select_shows(
    shows: list[Showtime],
    cfg: Config,
    now: datetime | None = None,
    venue: str | None = None,
    hall: str | None = None,
) -> list[Showtime]:
    """Apply the .env selection.  Unbookable shows are kept on purpose:
    availability may open before the list endpoint says ``selling``."""
    moment = now or _dhaka_now()
    venue = (venue if venue is not None else cfg.venue).lower()
    hall = (hall if hall is not None else cfg.hall).lower()
    movie = cfg.movie.lower()
    out: list[Showtime] = []

    for show in shows:
        if show.starts_at < moment - timedelta(minutes=10):
            continue
        if not cfg.movie_slug and movie and movie not in (show.movie or "").lower():
            continue
        if cfg.screen_format and normalize_format(show.format) != cfg.screen_format:
            continue
        if venue and venue not in (show.venue or "").lower():
            continue
        if hall and hall not in (show.hall or "").lower():
            continue
        if cfg.show_date and show.starts_at.strftime("%Y-%m-%d") != cfg.show_date:
            continue
        if cfg.show_time and show.starts_at.strftime("%H:%M") != cfg.show_time:
            continue
        out.append(show)

    out.sort(key=lambda item: item.starts_at)
    return out


def showtime_from_config(cfg: Config) -> Showtime:
    """The direct path: no catalog request, just the show id from .env."""
    when = _dhaka_now()
    text = cfg.show_date
    if cfg.show_date:
        if cfg.show_time:
            text += f"T{cfg.show_time}"
        try:
            when = datetime.fromisoformat(text)
        except ValueError:
            pass
    return Showtime(
        id=cfg.show_id,
        movie=cfg.movie or cfg.movie_slug or "movie",
        hall=cfg.hall or cfg.hall_id or "selected hall",
        venue=cfg.venue or cfg.venue_id,
        starts_at=when,
        format=cfg.screen_format,
        url=cfg.show_url or f"{WEB}/shows/{cfg.show_id}/seats",
        bookable=True,
    )


# ---------------------------------------------------------------------------
# booking
# ---------------------------------------------------------------------------
class FastBooking(Booking):
    """Warm the payment metadata before seats appear, then skip re-fetching it.

    ``Booking.pay`` normally fetches the PSP list and the terms version on every
    attempt.  Both are stable for the org, so fetching them once at start-up
    removes two requests from the race.
    """

    def __init__(self, *, psp: str, org_id: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self.psp_override = psp.strip()
        self.org_id = org_id.strip()
        self._psp_cache: dict[str, str] = {}
        self._terms_cache: dict[str, int | None] = {}
        self._authed = False
        self._authed_at = 0.0

    def warm_public(self) -> None:
        """Fetch terms/PSP with no account token; safe while only watching."""
        if self.org_id:
            self._psp(self.org_id)
            self._terms_version(self.org_id)

    def ensure_auth(self) -> None:
        """Exchange cookies for a token only when seats are actually lockable.

        The watcher can poll for hours without this being called, so the account
        never sees a stream of authenticated availability requests.
        """
        now = time.monotonic()
        if self._authed and now - self._authed_at < 240:
            return
        if self._authed:
            # The cached token is old; force a fresh exchange before a new hold.
            self.auth.token(force=True)
        else:
            self._token(required=True)
        self._authed = True
        self._authed_at = now

    def forget_auth(self) -> None:
        """Drop the cached token so anonymous polling resumes after a hold."""
        self._authed = False
        self._authed_at = 0.0
        if getattr(self.auth, "_token", None) is not None:
            self.auth._token = None

    def warm(self) -> None:
        self.warm_public()
        self.ensure_auth()

    def _psp(self, org_id: str | None) -> str:
        preset = self.psp_override
        if preset and preset.lower() != "auto":
            return preset
        key = org_id or ""
        if key not in self._psp_cache:
            self._psp_cache[key] = super()._psp(org_id)
        return self._psp_cache[key]

    def _terms_version(self, org_id: str | None) -> int | None:
        key = org_id or ""
        cached = self._terms_cache.get(key)
        if cached is not None:
            return cached
        value = super()._terms_version(org_id)
        self._terms_cache[key] = value
        return value


def _seat_ids(ids: list[str]) -> str:
    """Star can return ``K10, K9``; sort by row then seat number for display."""
    def key(seat_id: str) -> tuple[str, int]:
        match = re.search(r"(\d+)$", seat_id)
        if not match:
            return seat_id, 0
        return seat_id[: match.start()], int(match.group(1))

    return ",".join(sorted(ids, key=key))


def _clock(moment: datetime | None) -> str:
    return moment.astimezone().strftime("%H:%M:%S") if moment else "?"


def _release(booking: Booking, reservation: Reservation) -> None:
    try:
        booking.release(reservation)
    except Exception:  # noqa: BLE001 - cleanup is best effort
        pass


@dataclass
class Hit:
    show: Showtime
    block: SeatBlock
    reservation: Reservation | None = None
    booking: FastBooking | None = None


class Reporter:
    """Print a status line only when it changes, or every few seconds."""

    def __init__(self) -> None:
        self._last = ""
        self._at = 0.0

    def say(self, message: str, repeat: float = 10.0) -> None:
        now = time.monotonic()
        if message != self._last or now - self._at >= repeat:
            print(message, flush=True)
            self._last = message
            self._at = now


_KIND_ORDER = {SeatKind.STANDARD: 0, SeatKind.PREMIUM: 1, SeatKind.RECLINER: 2}


def _kind_from_category(category: str | None) -> SeatKind:
    text = (category or "").strip().lower()
    if "recliner" in text or "lounger" in text:
        return SeatKind.RECLINER
    if any(word in text for word in ("premium", "vip", "royal", "couple")):
        return SeatKind.PREMIUM
    return SeatKind.STANDARD


def _prices_by_kind(show: Showtime) -> dict[SeatKind, int]:
    prices: dict[SeatKind, int] = {}
    for item in show.pricing or []:
        try:
            price = int(item.get("price"))
        except (TypeError, ValueError):
            continue
        kind = _kind_from_category(item.get("category"))
        prices[kind] = max(prices.get(kind, 0), price)
    return prices


def _block_price(show: Showtime, block: SeatBlock) -> int | None:
    prices = _prices_by_kind(show)
    values = [prices[seat.kind] for seat in block.seats if seat.kind in prices]
    return max(values) if values else None


def _filter_blocks(
    show: Showtime, blocks: list[SeatBlock], cfg: Config
) -> list[SeatBlock]:
    """Drop recliners/over-budget blocks, then prefer regular seats.

    Star labels its ordinary 2D seats ``premium``; ``semi-recliner`` is the
    expensive kind.  A Doomsday 3D show can therefore look cheaper per seat but
    still be the wrong ticket, which is why the format filter runs earlier.
    """
    kept: list[SeatBlock] = []
    for block in blocks:
        if not cfg.allow_recliner and any(
            seat.kind is SeatKind.RECLINER for seat in block.seats
        ):
            continue
        if cfg.max_seat_price > 0:
            price = _block_price(show, block)
            if price is not None and price > cfg.max_seat_price * 100:
                continue
        kept.append(block)

    kept.sort(key=lambda item: (_KIND_ORDER.get(item.seats[0].kind, 0), item.score))
    return kept[: cfg.top]


def _blocks_for(
    adapter: Adapter, show: Showtime, cfg: Config
) -> tuple[SeatMap, list[SeatBlock]]:
    seat_map = adapter.seat_map(show)
    if seat_map.meta.get("online_sales_open") is False:
        return seat_map, []
    candidates = pick_best_blocks(
        seat_map,
        cfg.quantity,
        cfg.ranking(),
        limit=max(cfg.top * 20, 100),
    )
    return seat_map, _filter_blocks(show, candidates, cfg)


def _try_block(
    booking: FastBooking,
    show: Showtime,
    block: SeatBlock,
    cfg: Config,
) -> Reservation | None:
    reservation: Reservation | None = None
    try:
        reservation = booking.reserve(show, block.ids)
        if cfg.extend:
            reservation = booking.extend(reservation)
        reservation = booking.pay(reservation, PaymentMethod("handoff"))
        return reservation
    except SessionExpired:
        raise
    except CheckoutUnavailable:
        if reservation is not None:
            _release(booking, reservation)
        raise
    except Exception as exc:  # noqa: BLE001 - a lost block must not stop the run
        detail = str(exc).strip().replace("\n", " ")
        print(f"retry: {_seat_ids(block.ids)} failed: {detail[:220]}", flush=True)
        if reservation is not None:
            _release(booking, reservation)
        return None


def scan(
    adapter: Adapter,
    booking: FastBooking,
    finder: ShowFinder | None,
    cfg: Config,
    reporter: Reporter,
) -> Hit | None:
    shows = (
        [showtime_from_config(cfg)]
        if cfg.pinned
        else (finder.find() if finder else [])
    )
    if not shows:
        scan_note = f" · scanning {finder.scan_summary()}" if finder else ""
        reporter.say(f"waiting: no {cfg.target}{scan_note}")
        return None

    for show in shows:
        try:
            seat_map, blocks = _blocks_for(adapter, show, cfg)
        except Exception:
            if cfg.pinned:
                raise
            reporter.say(f"availability failed for {show.id}; retrying")
            continue

        if not blocks:
            if seat_map.meta.get("online_sales_open") is False:
                reporter.say(f"sales not open yet: {show}")
            else:
                reporter.say(
                    f"waiting: {show} · {seat_map.available_count} seats · "
                    f"no {cfg.quantity}-seat block"
                )
            continue

        if not cfg.arm or cfg.paused:
            return Hit(show, blocks[0])

        # This is the first account call in the whole run.  Public availability
        # polling above never sends cookies or an Authorization header.
        booking.ensure_auth()

        try:
            for index, block in enumerate(blocks, 1):
                print(
                    f"try  : {_seat_ids(block.ids)}  ({block.describe()})",
                    flush=True,
                )
                reservation = _try_block(booking, show, block, cfg)
                if reservation is not None:
                    return Hit(show, block, reservation, booking)
                print(f"retry: block {index} lost; next candidate", flush=True)
        except CheckoutUnavailable as exc:
            # A stale Next.js action / broken checkout is site-wide, so trying
            # the remaining blocks or halls would only hammer Star.  Wait for
            # the next poll (the action ids were already refreshed once).
            reporter.say(f"checkout unavailable: {str(exc)[:200]}")
            return None

    return None


# ---------------------------------------------------------------------------
# output
# ---------------------------------------------------------------------------
def _print_dry(hit: Hit, cfg: Config) -> None:
    print()
    print(f"show : {hit.show}")
    print(f"seats: {_seat_ids(hit.block.ids)}  ({hit.block.describe()})")
    print(
        "note : dry run; set DOOM_ARM=1 and DOOM_ACCEPT_TERMS=1 "
        "(or pass --yes --accept-terms) to buy"
    )


def _payment_text(
    hit: Hit, reservation: Reservation, headline: str, hint: bool = True
) -> str:
    lines = [
        headline,
        f"Movie: {hit.show.movie}",
        f"When : {hit.show.starts_at:%a %d %b %Y, %H:%M}",
        f"Where: {hit.show.venue} · {hit.show.hall}",
        f"Seats: {_seat_ids(reservation.seats)}",
        f"Order: {reservation.order_id}",
    ]
    if reservation.total:
        lines.append(f"Total: {reservation.total}")
    if reservation.expires_at:
        lines.append(f"Hold : until {_clock(reservation.expires_at)}")
    if reservation.payment_url:
        lines.append(f"Pay  : {reservation.payment_url}")
    if hint:
        lines.append("Reply /ok to stop the hold reminders.")
    return "\n".join(lines)


def _tg_send(bot: TelegramBot | None, text: str, chat_id: str | None = None) -> bool:
    if bot is None:
        return False
    try:
        bot.send(text, chat_id=chat_id)
        return True
    except TelegramError as exc:
        print(f"telegram: {exc} (the link is still printed locally)", flush=True)
        return False


def _tg_targets(cfg: Config, users: UserStore | None) -> list[str]:
    """Owner first, then every authorised user, without duplicates."""
    targets = [str(cfg.tg_chat or cfg.tg_owner or "")]
    for user in (users.users() if users is not None else []):
        if user not in targets:
            targets.append(user)
    return [item for item in targets if item]


def _tg_broadcast(
    bot: TelegramBot | None, cfg: Config, users: UserStore | None, text: str
) -> None:
    """Send a hold/payment notice to the owner and everyone they added."""
    if bot is None:
        return
    for chat_id in _tg_targets(cfg, users):
        _tg_send(bot, text, chat_id=chat_id)


def _watcher_status(
    cfg: Config, hit: Hit | None = None, finder: ShowFinder | None = None
) -> str:
    """Status reply sent when the user texts the bot /status."""
    lines = [
        "MOVIE WATCHER STATUS",
        f"movie: {cfg.movie or cfg.movie_slug}",
        f"target: {cfg.target}",
        f"format: {cfg.screen_format} · max ৳{cfg.max_seat_price:,.0f}/seat · "
        f"recliners {'allowed' if cfg.allow_recliner else 'off'}",
        f"armed: {'yes' if cfg.arm else 'no'}",
        f"paused: {'yes' if cfg.paused else 'no'}",
        f"seats: {cfg.quantity}",
        f"state: {'holding' if hit is not None and hit.reservation is not None else 'waiting'}",
    ]
    if finder is not None:
        lines.append(f"buy priority: {finder.scan_summary()}")
        info = finder._info_only_hall_ids()
        if info:
            lines.append(f"info-only halls: {len(info)}")
    if hit is not None and hit.reservation is not None:
        lines.append(f"seats: {list(hit.reservation.seats)}")
        lines.append(f"order: {hit.reservation.order_id}")
        if hit.reservation.expires_at:
            lines.append(f"hold: until {hit.reservation.expires_at.isoformat()}")
    return "\n".join(lines)


def _released_text(cfg: Config, finder: ShowFinder | None) -> str:
    """Reply text for /released: has the Doomsday show actually released?"""
    try:
        found = finder.find() if finder is not None else []
    except Exception as exc:  # noqa: BLE001 - report, keep watching
        return f"/released check failed: {str(exc)[:200]}"
    if found:
        return f"RELEASED — {found[0]}"
    return f"{cfg.movie or cfg.movie_slug} not released yet; still waiting."


# ---------------------------------------------------------------------------
# Telegram commands
# ---------------------------------------------------------------------------
def _help_text(is_owner: bool) -> str:
    lines = [
        "CINE-DOOM BOT",
        "",
        "/status — watcher state and current hold",
        "/link — resend the payment link",
        "/seats — seats and order of the current hold",
        "/released — check whether showtimes are published",
        "/force — drop the hold and try to buy again now",
        "/ok — I already paid; stop the reminders",
        "/whoami — your Telegram id and role",
        "/ping — liveness check",
        "/version — build and runtime info",
        "/config — current .env selection",
        "/help — this list",
    ]
    if is_owner:
        lines += [
            "",
            "OWNER COMMANDS",
            "/add <id> [id...] — authorise users",
            "/remove <id> — remove a user",
            "/users — list authorised users",
            "/pause — stop buying, keep the current hold",
            "/resume — resume buying",
            "/arm — enable buying",
            "/disarm — disable buying, keep the current hold",
            "/cancel — release the hold and pause",
            "/stop — release the hold and exit the watcher",
            "/reboot — restart and reload .env",
        ]
    lines += [
        "",
        "Users can find their id with /whoami and send it to the owner.",
    ]
    return "\n".join(lines)


def _git_rev() -> str:
    try:
        done = subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _version_text(cfg: Config) -> str:
    return "\n".join(
        [
            f"cine-doom {VERSION}",
            f"rev: {_git_rev() or 'unknown'}",
            f"python: {platform.python_version()}",
            f"host: {platform.node()}",
            f"movie: {cfg.movie or cfg.movie_slug}",
        ]
    )


def _config_text(cfg: Config) -> str:
    price = (
        f"৳{cfg.max_seat_price:,.0f}/seat" if cfg.max_seat_price > 0 else "none"
    )
    users_line = ""
    if cfg.tg_owner:
        users_line = f"owner: {cfg.tg_owner}"
    return "\n".join(
        [
            "CONFIG",
            f"movie: {cfg.movie or cfg.movie_slug}",
            f"slug: {cfg.movie_slug}",
            f"url: {cfg.movie_url}",
            f"target: {cfg.target}",
            f"format: {cfg.screen_format}",
            f"quantity: {cfg.quantity}",
            f"price cap: {price}",
            f"recliners: {'allowed' if cfg.allow_recliner else 'no'}",
            f"ideal row: {cfg.ideal_row_ratio:.2f}",
            f"top blocks: {cfg.top}",
            f"uniform seats: {'yes' if cfg.uniform_kind else 'no'}",
            f"watch: {'yes' if cfg.watch else 'no'}",
            f"arm: {'yes' if cfg.arm else 'no'}",
            f"paused: {'yes' if cfg.paused else 'no'}",
            f"interval: {cfg.interval:g}s",
            f"tg resend: {cfg.tg_resend:g}s",
            f"cookies: {cfg.cookies or '(default)'}",
            users_line,
        ]
    ).strip()


def _handle_command(
    message: Message,
    cfg: Config,
    bot: TelegramBot,
    users: UserStore,
    hit: Hit | None = None,
    finder: ShowFinder | None = None,
) -> str | None:
    """Handle one Telegram message.

    Returns an action token for the caller when something must be released or
    the process must change state: ``ok``, ``force``, ``cancel``, ``stop`` or
    ``reboot``.  Everything else is answered here and returns ``None``.
    """
    sender = message.user_id or message.chat_id
    chat_id = message.chat_id

    def say(text: str) -> None:
        _tg_send(bot, text, chat_id=chat_id)

    if not users.allows(sender):
        say(
            "Not authorised.\n"
            f"Your id: {sender or 'unknown'}\n"
            f"Ask the owner to run /add {sender or '<id>'}."
        )
        print(f"telegram: ignored command from unauthorised {sender}", flush=True)
        return None

    owner = users.is_owner(sender)
    command = message.command
    if not command.startswith("/"):
        command = f"/{command}"
    args = message.args

    owner_only = {
        "/add",
        "/remove",
        "/users",
        "/pause",
        "/resume",
        "/arm",
        "/disarm",
        "/cancel",
        "/stop",
        "/reboot",
    }
    if command in owner_only and not owner:
        say(f"{command} is owner-only.")
        return None

    if command in ("/start", "/help"):
        say(_help_text(owner))
    elif command == "/status":
        say(_watcher_status(cfg, hit, finder))
    elif command == "/link":
        if hit is not None and hit.reservation is not None:
            say(
                _payment_text(
                    hit, hit.reservation, "CURRENT HOLD", hint=False
                )
            )
        else:
            say("Nothing is held right now.")
    elif command == "/seats":
        if hit is not None and hit.reservation is not None:
            reservation = hit.reservation
            say(
                "\n".join(
                    [
                        f"show: {hit.show}",
                        f"seats: {_seat_ids(reservation.seats)}",
                        f"order: {reservation.order_id}",
                        f"total: {reservation.total or '-'}",
                        f"hold: until {_clock(reservation.expires_at)}"
                        if reservation.expires_at
                        else "hold: unknown",
                    ]
                )
            )
        else:
            say("Nothing is held right now.")
    elif command == "/released":
        say(_released_text(cfg, finder))
    elif command == "/ping":
        say(f"pong · {_dhaka_now():%Y-%m-%d %H:%M:%S} (Dhaka)")
    elif command == "/whoami":
        role = "owner" if owner else "authorised user"
        say(f"id: {sender}\nrole: {role}\nchat: {chat_id}")
    elif command == "/version":
        say(_version_text(cfg))
    elif command == "/config":
        say(_config_text(cfg))
    elif command == "/users":
        listing = "\n".join(f"- {user}" for user in users.users()) or "(none)"
        say(f"owner: {users.owner or '-'}\nauthorised users:\n{listing}")
    elif command == "/add":
        if not args:
            say("usage: /add <telegram user id> [more ids]")
            return None
        added: list[str] = []
        skipped: list[str] = []
        for raw in args:
            candidate = normalize_id(raw)
            if not candidate:
                skipped.append(f"{raw} (not an id)")
            elif candidate == users.owner:
                skipped.append(f"{raw} (owner)")
            elif users.add(candidate):
                added.append(candidate)
            else:
                skipped.append(f"{raw} (already added)")
        lines = []
        if added:
            lines.append("added: " + ", ".join(added))
        if skipped:
            lines.append("skipped: " + ", ".join(skipped))
        say("\n".join(lines) or "nothing to do")
    elif command == "/remove":
        if not args:
            say("usage: /remove <telegram user id>")
            return None
        removed = [raw for raw in args if users.remove(raw)]
        say("removed: " + ", ".join(removed) if removed else "no matching user")
    elif command == "/pause":
        cfg.paused = True
        say("Paused: no new seats will be bought. Current hold (if any) stays.")
    elif command == "/resume":
        cfg.paused = False
        say("Resumed: buying is enabled again.")
    elif command == "/arm":
        cfg.arm = True
        cfg.paused = False
        say("Armed: a lockable block will be held.")
    elif command == "/disarm":
        cfg.arm = False
        say("Disarmed: no new seats will be bought. Current hold (if any) stays.")
    elif command == "/force":
        say("Forcing a fresh buy attempt now...")
        return "force"
    elif command == "/ok":
        return "ok"
    elif command == "/cancel":
        cfg.paused = True
        say("Releasing the hold and pausing.")
        return "cancel"
    elif command == "/stop":
        say("Stopping the watcher.")
        return "stop"
    elif command == "/reboot":
        say(f"Rebooting (was pid {os.getpid()}); .env will be reloaded.")
        return "reboot"
    else:
        say(f"Unknown command {command}. Send /help.")
    return None


def _clean_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """Drop the bot's own variables so a re-exec rereads ``.env``."""
    source = os.environ if environ is None else environ
    return {
        key: value
        for key, value in source.items()
        if not (
            key.startswith("DOOM_")
            or key.startswith("CINE_")
            or key.startswith("TELEGRAM_")
        )
    }


def _reboot(bot: TelegramBot | None = None) -> None:
    """Re-exec this script so ``.env`` is read again.

    ``load_dotenv`` only fills variables that are missing, so the current
    ``DOOM_*``/``CINE_*`` values must be removed from the environment first or
    the new process would inherit the old config.
    """
    if bot is not None:
        try:
            bot.save_offset()
        except Exception:  # noqa: BLE001 - best effort before exec
            pass
    env = _clean_env()
    argv = [sys.executable, str(REPO / "doom.py"), *sys.argv[1:]]
    print("reboot: re-exec with .env reloaded", flush=True)
    try:
        os.execve(sys.executable, argv, env)
    except OSError as exc:
        _tg_send(bot, f"Reboot failed: {exc}")
        print(f"reboot failed: {exc}", flush=True)


def _print_hold(hit: Hit, reservation: Reservation, elapsed: float | None = None) -> None:
    print()
    print(f"show : {hit.show}")
    print(f"seats: {_seat_ids(reservation.seats)}  ({hit.block.describe()})")
    print(f"order: {reservation.order_id}")
    if reservation.total:
        print(f"total: {reservation.total}")
    if reservation.expires_at:
        print(f"hold : until {_clock(reservation.expires_at)}")
    if reservation.payment_url:
        print(f"pay  : {reservation.payment_url}")
    if elapsed is not None:
        print(f"ready: {elapsed:.2f}s")


def _poll_payment(
    booking: FastBooking,
    reservation: Reservation,
    seconds: int,
    poll: int,
    bot: TelegramBot | None = None,
    show: Showtime | None = None,
) -> Reservation:
    deadline = time.time() + max(0, seconds)
    last = None
    while time.time() < deadline:
        if reservation.status != last:
            print(f"status: {reservation.status}", flush=True)
            last = reservation.status
        if reservation.is_final:
            break
        time.sleep(max(1, poll))
        try:
            reservation = booking.poll(reservation)
        except Exception:  # noqa: BLE001 - keep the last known status
            pass

    if reservation.status == "paid":
        message = f"PAID — ticket confirmed.\n{show}\nSeats: {_seat_ids(reservation.seats)}"
        _tg_send(bot, message)
        notify("Ticket confirmed", f"{show} · {_seat_ids(reservation.seats)}")
        print("paid: check your email for the ticket.")
    else:
        print(
            f"payment: {reservation.status}; finish it in the browser "
            "before the hold expires."
        )
    return reservation


def _finish(
    hit: Hit, cfg: Config, started: float, bot: TelegramBot | None = None
) -> int:
    booking = hit.booking
    reservation = hit.reservation
    assert booking is not None and reservation is not None
    _print_hold(hit, reservation, time.monotonic() - started)

    url = reservation.payment_url
    if not url:
        print("no payment link was returned; check the order on the site.")
        return 1

    _tg_send(
        bot,
        _payment_text(
            hit, reservation, f"{hit.show.movie or cfg.movie or 'MOVIE'} — SEATS HELD"
        ),
    )
    notify(
        f"{hit.show.movie or cfg.movie or 'Movie'} seats held",
        f"{_seat_ids(reservation.seats)} · {reservation.total or ''}\n{url}",
    )

    if cfg.open_browser:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001 - no browser on this machine is fine
            pass

    if cfg.pay_wait > 0:
        reservation = _poll_payment(
            booking, reservation, cfg.pay_wait, cfg.pay_poll, bot, hit.show
        )
    else:
        print("open the link now; the hold is time-limited.")
    return 0


def _next_extend_at(reservation: Reservation, cfg: Config) -> float:
    if not cfg.extend:
        return float("inf")
    expiry = reservation.expires_at
    if expiry is not None:
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        remaining = (expiry - datetime.now(timezone.utc)).total_seconds()
        return time.monotonic() + max(5.0, remaining - cfg.extend_before)
    return time.monotonic() + max(30.0, cfg.tg_resend)


def _cancel_release(booking: FastBooking, reservation: Reservation) -> None:
    try:
        booking.cancel_payment(reservation)
    except Exception:  # noqa: BLE001 - cleanup is best effort
        pass
    _release(booking, reservation)


def _watch_hold(
    hit: Hit,
    cfg: Config,
    bot: TelegramBot,
    started: float,
    finder: ShowFinder | None = None,
    commands_ready: bool = True,
    users: UserStore | None = None,
) -> int | None:
    """Keep the seats locked and resend the link until /ok.

    Telegram reminders are cheap and do not touch Star.  The account is only
    used for the actual hold, a rare extend, and a low-frequency status check.
    """
    booking = hit.booking
    reservation = hit.reservation
    assert booking is not None and reservation is not None
    if users is None:
        users = UserStore(TG_USERS_FILE, owner=cfg.tg_owner or cfg.tg_chat)

    _print_hold(hit, reservation, time.monotonic() - started)
    hold_text = _payment_text(
        hit, reservation, f"{hit.show.movie or cfg.movie or 'MOVIE'} — SEATS HELD"
    )
    _tg_broadcast(bot, cfg, users, hold_text)
    notify(
        f"{hit.show.movie or cfg.movie or 'Movie'} seats held",
        f"{_seat_ids(reservation.seats)} · {reservation.total or ''}\n"
        f"{reservation.payment_url or ''}",
    )

    if cfg.open_browser and reservation.payment_url:
        try:
            webbrowser.open(reservation.payment_url)
        except Exception:  # noqa: BLE001
            pass

    stop_at = (
        time.monotonic() + cfg.tg_max_minutes * 60
        if cfg.tg_max_minutes > 0
        else None
    )
    next_remind = time.monotonic() + cfg.tg_resend
    next_extend = _next_extend_at(reservation, cfg)
    next_status = time.monotonic() + cfg.status_poll
    reminder = 1

    while True:
        now = time.monotonic()
        if stop_at is not None and now >= stop_at:
            _tg_send(bot, "Gave up waiting for /ok; releasing the seats.")
            print("watch: max hold time reached; releasing.", flush=True)
            _cancel_release(booking, reservation)
            return 1

        wait = min(
            cfg.tg_poll,
            max(0.0, next_remind - now),
            max(0.0, next_extend - now),
            max(0.0, next_status - now),
        )
        if not commands_ready:
            # A failed startup drain may still have old /ok or /force commands
            # queued; discard them before reading anything while holding.
            try:
                bot.drain()
                commands_ready = True
            except TelegramError as exc:
                print(f"telegram: {exc}; retrying drain", flush=True)
                time.sleep(1)
        message = None
        if commands_ready:
            try:
                message = bot.next_message(max(0.1, wait))
            except TelegramError as exc:
                print(f"telegram: {exc}; retrying", flush=True)
                time.sleep(1)
                message = None

        if message is not None:
            action = _handle_command(
                message, cfg, bot, users, hit=hit, finder=finder
            )
            if action == "ok":
                _tg_broadcast(
                    bot,
                    cfg,
                    users,
                    _payment_text(
                        hit,
                        reservation,
                        "/ok received — I stopped re-locking. Pay now.",
                        hint=False,
                    ),
                )
                print("telegram: /ok received; stopped re-locking.", flush=True)
                if cfg.pay_wait > 0:
                    _poll_payment(
                        booking, reservation, cfg.pay_wait, cfg.pay_poll, bot, hit.show
                    )
                return 0
            if action == "force":
                # Drop the current hold and immediately try a fresh buy.
                _cancel_release(booking, reservation)
                print(
                    "telegram: /force received; releasing hold and re-attempting.",
                    flush=True,
                )
                return None
            if action == "cancel":
                _cancel_release(booking, reservation)
                print("telegram: /cancel received; released and paused.", flush=True)
                return None
            if action == "stop":
                _cancel_release(booking, reservation)
                print("telegram: /stop received; released and exiting.", flush=True)
                return 0
            if action == "reboot":
                _cancel_release(booking, reservation)
                print("telegram: /reboot received; released and restarting.", flush=True)
                _reboot(bot)
                return 0

        now = time.monotonic()
        if now >= next_status:
            try:
                updated = booking.poll(reservation)
            except Exception:  # noqa: BLE001 - keep the last known status
                updated = reservation
            if updated.status == "paid":
                _tg_broadcast(
                    bot,
                    cfg,
                    users,
                    f"PAID — ticket confirmed.\n{hit.show}\n"
                    f"Seats: {_seat_ids(updated.seats)}",
                )
                notify(
                    "Ticket confirmed",
                    f"{hit.show} · {_seat_ids(updated.seats)}",
                )
                print("paid: ticket confirmed.", flush=True)
                return 0
            if updated.status in ("failed", "expired"):
                _tg_send(
                    bot,
                    f"Payment session {updated.status}; re-locking seats...",
                )
                print(f"watch: payment {updated.status}; re-locking.", flush=True)
                _cancel_release(booking, updated)
                return None
            reservation = updated
            next_status = now + cfg.status_poll

        if now >= next_remind:
            reminder += 1
            _tg_send(
                bot,
                _payment_text(
                    hit,
                    reservation,
                    f"REMINDER {reminder} — reply /ok to stop the reminders",
                ),
            )
            print(f"watch: reminder {reminder} sent.", flush=True)
            next_remind = now + cfg.tg_resend

        if now >= next_extend:
            try:
                reservation = booking.extend(reservation)
                print(
                    f"extend: hold now until {_clock(reservation.expires_at)}",
                    flush=True,
                )
                next_extend = _next_extend_at(reservation, cfg)
            except Exception as exc:  # noqa: BLE001 - try a fresh lock
                _tg_send(
                    bot,
                    f"Hold lost: {str(exc)[:160]}\nRe-locking now...",
                )
                print(f"watch: hold lost: {exc}", flush=True)
                _cancel_release(booking, reservation)
                return None


def _start_text(cfg: Config) -> str:
    price = (
        f"max ৳{cfg.max_seat_price:,.0f}/seat"
        if cfg.max_seat_price > 0
        else "no price cap"
    )
    recliner = "recliners allowed" if cfg.allow_recliner else "no recliners"
    return (
        f"{cfg.movie or cfg.movie_slug or 'Movie'} watcher started.\n"
        f"Movie: {cfg.movie or cfg.movie_slug or 'movie'} ({cfg.movie_slug or 'title match'})\n"
        f"Target: {cfg.target}\n"
        f"Format: {cfg.screen_format} · {price} · {recliner}\n"
        "I poll only public availability while watching; I sign in only when "
        "a matching show has a lockable block.\n"
        "When I lock seats I will send the payment link here. "
        "Reply /ok to stop the hold reminders. Send /help for commands."
    )


def _sleep_interval(cfg: Config) -> float:
    if cfg.jitter <= 0:
        return cfg.interval
    return max(0.1, cfg.interval * random.uniform(1 - cfg.jitter, 1 + cfg.jitter))


def _force_buy(
    adapter: Adapter,
    booking: FastBooking,
    finder: ShowFinder | None,
    cfg: Config,
    bot: TelegramBot,
    started: float,
    users: UserStore | None = None,
) -> int | None:
    """Run one fresh buy attempt (Telegram ``/force`` command)."""
    if not cfg.arm or cfg.paused:
        _tg_send(bot, "/force ignored: buying is off. Send /arm or /resume first.")
        print("telegram: /force ignored; not armed or paused.", flush=True)
        return None
    reporter = Reporter()
    try:
        hit = scan(adapter, booking, finder, cfg, reporter)
    except Exception as exc:  # noqa: BLE001 - /force must not kill the watcher
        reply = f"/force buy failed: {str(exc)[:200]}"
        _tg_send(bot, reply)
        print(f"telegram: {reply}", flush=True)
        return None
    if hit is None:
        _tg_send(
            bot,
            f"/force: no {cfg.movie or cfg.movie_slug} seat block found right now; "
            "still watching.",
        )
        print("telegram: /force buy found nothing.", flush=True)
        return None
    if hit.reservation is None:
        _print_dry(hit, cfg)
        _tg_send(bot, f"/force dry run: {hit.show} · {_seat_ids(hit.block.ids)}")
        return None
    return _watch_hold(hit, cfg, bot, started, finder, users=users)


def watch_loop(
    adapter: Adapter,
    booking: FastBooking,
    finder: ShowFinder | None,
    cfg: Config,
    bot: TelegramBot,
    users: UserStore | None = None,
) -> int:
    started = time.monotonic()
    deadline = started + cfg.max_wait if cfg.max_wait > 0 else None
    reporter = Reporter()
    attempt = 0
    if users is None:
        users = UserStore(TG_USERS_FILE, owner=cfg.tg_owner or cfg.tg_chat)

    drained = False
    try:
        bot.drain()
        drained = True
    except TelegramError as exc:
        print(
            f"telegram: drain failed ({exc}); will retry before reading commands",
            flush=True,
        )
    if cfg.tg_start:
        _tg_send(bot, _start_text(cfg))

    while True:
        attempt += 1
        try:
            hit = scan(adapter, booking, finder, cfg, reporter)
        except SessionExpired as exc:
            _tg_send(
                bot,
                f"Login needed: {exc}\nWatcher stopped so it does not keep "
                "retrying your account.",
            )
            print(f"login needed: {exc}", flush=True)
            return 2
        except Exception as exc:  # noqa: BLE001
            if cfg.pinned and attempt == 1:
                _tg_send(bot, f"Could not read show {cfg.show_id}: {exc}")
                print(f"could not read show {cfg.show_id}: {exc}")
                return 2
            reporter.say(f"poll failed: {str(exc)[:200]}")
            hit = None

        if hit is not None and hit.reservation is not None:
            result = _watch_hold(
                hit, cfg, bot, started, finder, commands_ready=drained, users=users
            )
            if result is not None:
                return result
            # The hold was lost.  Drop the token and go back to anonymous
            # polling; the next lock will exchange cookies again.
            booking.forget_auth()
            reporter = Reporter()
            continue

        if hit is not None:
            if not cfg.arm or cfg.paused:
                # The watcher is running but not buying: keep polling quietly for
                # a lockable block instead of exiting.
                why = "paused" if cfg.paused else "arm to buy"
                reporter.say(
                    f"dry run candidate: {hit.show} · {_seat_ids(hit.block.ids)} "
                    f"· {why}"
                )
                time.sleep(_sleep_interval(cfg))
                continue
            _print_dry(hit, cfg)
            return 0

        if hit is None:
            # While waiting for a lockable block, keep listening on Telegram for
            # /status (or /ok) so the user can check liveness or stop the watcher.
            # Telegram rate-limits getUpdates; back off instead of dying.
            if not drained:
                # The startup drain failed, so queued /ok or /force commands
                # may still be waiting.  Discard them before listening again.
                try:
                    bot.drain()
                    drained = True
                except TelegramError as exc:
                    print(f"telegram: {exc}; retrying drain", flush=True)
                    time.sleep(min(30.0, max(5.0, cfg.tg_poll * 5)))
            message = None
            if drained:
                try:
                    message = bot.next_message(max(0.1, _sleep_interval(cfg)))
                except TelegramError as exc:
                    print(f"telegram: {exc}; retrying", flush=True)
                    time.sleep(min(30.0, max(5.0, cfg.tg_poll * 5)))
                    message = None
            if message is not None:
                action = _handle_command(
                    message, cfg, bot, users, hit=None, finder=finder
                )
                if action == "ok":
                    _tg_send(
                        bot,
                        "Stop requested via /ok; nothing is being held right now.",
                        chat_id=message.chat_id,
                    )
                    print("telegram: /ok received while waiting.", flush=True)
                elif action == "force":
                    # User forced a fresh buy attempt; rescan and hold if possible.
                    print(
                        "telegram: /force received; running a fresh buy attempt.",
                        flush=True,
                    )
                    result = _force_buy(
                        adapter, booking, finder, cfg, bot, started, users=users
                    )
                    if result is not None:
                        return result
                elif action == "stop":
                    print("telegram: /stop received while waiting.", flush=True)
                    return 0
                elif action == "reboot":
                    print("telegram: /reboot received while waiting.", flush=True)
                    _reboot(bot)
                    return 0

        if deadline is not None and time.monotonic() >= deadline:
            _tg_send(bot, f"Timed out waiting for {cfg.movie or cfg.movie_slug} seats.")
            print(f"timed out after {cfg.max_wait:.0f}s without a seat.")
            return 1

        time.sleep(_sleep_interval(cfg))


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------
def _apply_args(cfg: Config, args: argparse.Namespace) -> None:
    if args.dry_run:
        cfg.arm = False
        if args.yes:
            print("note: --dry-run wins over --yes; nothing will be held.")
    if args.yes:
        cfg.arm = True
    if args.accept_terms:
        cfg.accept_terms = True
    if args.show_id is not None:
        cfg.show_id = show_id_from_url(args.show_id) or args.show_id.strip()
    if args.show_url is not None:
        cfg.show_url = args.show_url.strip()
        cfg.show_id = show_id_from_url(cfg.show_url) or cfg.show_id
    if args.pin_show:
        cfg.pin_show = True
    if args.movie is not None:
        cfg.movie = args.movie.strip()
    if args.movie_url is not None:
        cfg.movie_url = args.movie_url.strip()
        cfg.movie_slug = movie_slug_from_url(cfg.movie_url) or cfg.movie_slug
    if args.movie_slug is not None:
        cfg.movie_slug = args.movie_slug.strip().lower()
    if args.venue is not None:
        cfg.venue = args.venue.strip()
    if args.venue_id is not None:
        cfg.venue_id = args.venue_id.strip()
    if args.hall is not None:
        cfg.hall = args.hall.strip()
    if args.hall_id is not None:
        cfg.hall_id = args.hall_id.strip()
    if args.hall_fallback is not None:
        cfg.hall_fallbacks = [
            item.strip()
            for item in args.hall_fallback.split(",")
            if item.strip()
        ]
    if args.hall_fallback_info is not None:
        cfg.hall_fallback_info = [
            item.strip()
            for item in args.hall_fallback_info.split(",")
            if item.strip()
        ]
    if args.format is not None:
        cfg.screen_format = normalize_format(args.format) or "2D"
    if args.max_seat_price is not None:
        cfg.max_seat_price = max(0.0, args.max_seat_price)
    if args.allow_recliner:
        cfg.allow_recliner = True
    if args.date is not None:
        cfg.show_date = args.date.strip()
    if args.time is not None:
        cfg.show_time = args.time.strip()
    if args.quantity is not None:
        cfg.quantity = max(1, args.quantity)
    if args.phone is not None:
        cfg.phone = args.phone.strip()
    if args.cookies is not None:
        cfg.cookies = args.cookies.strip()
    if args.interval is not None:
        cfg.interval = max(0.1, args.interval)
    if args.top is not None:
        cfg.top = max(1, args.top)
    if args.ideal is not None:
        cfg.ideal_row_ratio = args.ideal
    if args.min_row is not None:
        cfg.min_row_ratio = args.min_row
    if args.max_row is not None:
        cfg.max_row_ratio = args.max_row
    if args.wheelchair:
        cfg.wheelchair = True
    if args.no_extend:
        cfg.extend = False
    if args.no_open:
        cfg.open_browser = False
    if args.wait is not None:
        cfg.pay_wait = max(0, args.wait)
    if args.poll is not None:
        cfg.pay_poll = max(1, args.poll)
    if args.max_wait is not None:
        cfg.max_wait = max(0.0, args.max_wait)
    if args.psp is not None:
        cfg.psp = args.psp.strip() or "sslcommerz"
    if args.org_id is not None:
        cfg.org_id = args.org_id.strip() or DEFAULT_ORG
    if args.watch:
        cfg.watch = True
    if args.tg_resend is not None:
        cfg.tg_resend = max(5.0, args.tg_resend)
    if args.tg_poll is not None:
        cfg.tg_poll = max(0.5, args.tg_poll)
    if args.tg_max_minutes is not None:
        cfg.tg_max_minutes = max(0.0, args.tg_max_minutes)
    if args.status_poll is not None:
        cfg.status_poll = max(5.0, args.status_poll)
    if args.extend_before is not None:
        cfg.extend_before = max(5.0, args.extend_before)
    if args.jitter is not None:
        cfg.jitter = min(0.45, max(0.0, args.jitter))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="doom.py",
        description=(
            "Fast ticket buyer: reads the movie URL, venue, and hall from .env, "
            "holds the best seats, and prints the SSLCommerz link."
        ),
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="show the best block without holding"
    )
    parser.add_argument(
        "--once", action="store_true", help="one scan, then exit (even when armed)"
    )
    parser.add_argument(
        "--yes", action="store_true", help="arm: hold seats and start payment"
    )
    parser.add_argument(
        "--accept-terms",
        action="store_true",
        help="confirm you accept the checkout terms (required with --yes)",
    )
    parser.add_argument(
        "--show-id",
        help="pin one show id (requires --pin-show; usually unnecessary)",
    )
    parser.add_argument(
        "--show-url",
        help="pin a /shows/<id>/seats URL (requires --pin-show)",
    )
    parser.add_argument(
        "--pin-show",
        action="store_true",
        help="trust DOOM_SHOW_ID/DOOM_SHOW_URL instead of discovery",
    )
    parser.add_argument(
        "--movie",
        help="optional title fallback (normally derived from DOOM_MOVIE_URL)",
    )
    parser.add_argument(
        "--movie-url",
        help="stable movie page, e.g. https://starcineplex.com/movies/avengers-doomsday",
    )
    parser.add_argument("--movie-slug", help="stable movie slug, e.g. avengers-doomsday")
    parser.add_argument("--venue", help="venue/branch name filter")
    parser.add_argument("--venue-id", help="exact venue id from --halls")
    parser.add_argument("--hall", help="hall name filter")
    parser.add_argument("--hall-id", help="exact hall id from --halls")
    parser.add_argument(
        "--hall-fallback",
        help="fallback hall id/name (repeatable or comma-separated, priority order)",
    )
    parser.add_argument(
        "--hall-fallback-info",
        help="info-only hall id/name (never auto-buy; e.g. other cities)",
    )
    parser.add_argument(
        "--format",
        help="strict screen format (default: 2D; never matches 3D)",
    )
    parser.add_argument(
        "--max-seat-price",
        type=float,
        help="max taka per seat (0 = no cap)",
    )
    parser.add_argument(
        "--allow-recliner",
        action="store_true",
        help="also consider recliner/semi-recliner seats",
    )
    parser.add_argument("--date", help="ISO date, e.g. 2026-12-05")
    parser.add_argument("--time", help="showtime as HH:MM, e.g. 19:15")
    parser.add_argument("-q", "--quantity", type=int, help="seats in one block")
    parser.add_argument("--phone", help="booking mobile (or DOOM_PHONE / CINE_PHONE)")
    parser.add_argument("--cookies", help="path to an exported cookies.txt")
    parser.add_argument("--interval", type=float, help="seconds between availability polls")
    parser.add_argument("--top", type=int, help="fallback blocks to try")
    parser.add_argument("--ideal", type=float, help="ideal row depth, 0=front 1=back")
    parser.add_argument("--min-row", type=float)
    parser.add_argument("--max-row", type=float)
    parser.add_argument("--wheelchair", action="store_true")
    parser.add_argument("--no-extend", action="store_true", help="skip extend-lock")
    parser.add_argument("--no-open", action="store_true", help="do not open the link")
    parser.add_argument(
        "--wait", type=int, help="seconds to poll for payment after the link (0=exit)"
    )
    parser.add_argument("--poll", type=int, help="seconds between payment status checks")
    parser.add_argument(
        "--max-wait",
        type=float,
        help="max seconds to wait for seats (0=forever when armed)",
    )
    parser.add_argument("--psp", help="payment provider (default: sslcommerz; auto=discover)")
    parser.add_argument("--org-id", help="org id used for terms/methods prefetch")
    parser.add_argument(
        "--watch",
        action="store_true",
        help="keep the hold alive and resend the link until /ok on Telegram",
    )
    parser.add_argument(
        "--tg-resend",
        type=float,
        help="seconds between Telegram link reminders",
    )
    parser.add_argument(
        "--tg-poll",
        type=float,
        help="seconds between Telegram /ok checks",
    )
    parser.add_argument(
        "--tg-max-minutes",
        type=float,
        help="stop reminding after this many minutes (0=until /ok)",
    )
    parser.add_argument(
        "--status-poll",
        type=float,
        help="seconds between authenticated payment-status checks",
    )
    parser.add_argument(
        "--extend-before",
        type=float,
        help="extend the hold this many seconds before it expires",
    )
    parser.add_argument(
        "--jitter",
        type=float,
        help="randomize the public poll interval by this fraction (0-0.45)",
    )
    parser.add_argument(
        "--halls",
        action="store_true",
        help="download every venue/hall id into doom_halls.json and print them",
    )
    parser.add_argument(
        "--setup",
        action="store_true",
        help="interactively write the watcher/Telegram settings to .env",
    )
    parser.add_argument(
        "--tg-test",
        action="store_true",
        help="send a test Telegram message and exit",
    )
    return parser


def _make_bot(cfg: Config) -> TelegramBot | None:
    if not (cfg.tg_token and cfg.tg_chat):
        return None
    try:
        return TelegramBot(
            cfg.tg_token, cfg.tg_chat, offset_path=TG_OFFSET_FILE
        )
    except ValueError as exc:
        print(f"telegram config error: {exc}")
        return None


def _setup_ask(prompt: str, current: str = "", secret: bool = False) -> str:
    if current:
        hint = " [set]" if secret else f" [{current}]"
    else:
        hint = ""
    try:
        if secret:
            raw = getpass.getpass(f"{prompt}{hint}: ")
        else:
            raw = input(f"{prompt}{hint}: ")
    except (EOFError, KeyboardInterrupt):
        print()
        raise SystemExit(2) from None
    return raw.strip() or current


def _setup_bool(prompt: str, default: bool) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    try:
        raw = input(f"{prompt} {suffix}: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        raise SystemExit(2) from None
    if not raw:
        return default
    return raw in {"y", "yes", "1", "true", "on"}


def _venue_name(venue: dict) -> str:
    """Venue name from either a catalog dict or a saved-catalog entry."""
    name = venue.get("name")
    if isinstance(name, dict):
        return (name.get("en") or "").strip()
    return (name or "").strip()


def _venue_sort_key(venue: dict) -> str:
    """The exact ordering used by ``--halls`` (case-sensitive name sort)."""
    return _venue_name(venue)


def _sorted_venues(venues: list[dict]) -> list[dict]:
    return sorted(venues, key=_venue_sort_key)


def build_hall_catalog(adapter: Adapter | None = None) -> dict:
    """Fetch every venue and hall id from the public catalog."""
    adapter = adapter or Adapter()
    halls = adapter.halls()
    venues: list[dict] = []
    for venue in _sorted_venues(adapter.venues()):
        venue_id = venue["id"]
        own = [
            {
                "id": hall["id"],
                "name": (hall.get("name") or {}).get("en") or "",
                "tier": hall.get("tier") or "",
                "capacity": hall.get("capacity") or 0,
            }
            for hall in halls
            if hall.get("venueId") == venue_id
        ]
        own.sort(key=lambda item: item["name"])
        venues.append(
            {
                "id": venue_id,
                "name": (venue.get("name") or {}).get("en") or "",
                "city": venue.get("cityName") or "",
                "short_code": venue.get("shortCode") or "",
                "halls": own,
            }
        )
    return {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "venues": venues,
    }


def save_hall_catalog(catalog: dict, path: Path = HALLS_FILE) -> None:
    path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def load_hall_catalog(path: Path = HALLS_FILE) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("venues"), list):
        return None
    return data


def print_hall_catalog(catalog: dict) -> None:
    venues = _sorted_venues(catalog.get("venues") or [])
    for venue_index, venue in enumerate(venues, 1):
        print(
            f"[{venue_index}] {_venue_name(venue) or '?'}"
            f" ({venue.get('city') or '?'}) · id {venue.get('id')}"
        )
        for hall_index, hall in enumerate(venue.get("halls") or [], 1):
            tier = f" · {hall['tier']}" if hall.get("tier") else ""
            capacity = (
                f" · {hall['capacity']} seats" if hall.get("capacity") else ""
            )
            print(
                f"    {venue_index}.{hall_index} {hall.get('name', '?')}"
                f"{tier}{capacity} · id {hall.get('id')}"
            )
    print()
    print(f"catalog: {HALLS_FILE}")


def run_halls() -> int:
    print("Fetching venues and halls from Star...")
    try:
        catalog = build_hall_catalog(Adapter())
    except Exception as exc:  # noqa: BLE001 - a network error is the answer
        cached = load_hall_catalog()
        if cached is None:
            print(f"could not fetch the hall catalog: {exc}")
            return 1
        print(f"network error ({exc}); printing the saved catalog instead.")
        catalog = cached
    save_hall_catalog(catalog)
    print_hall_catalog(catalog)
    return 0


def _catalog_venue_pick(
    catalog: dict, current_id: str, current_name: str
) -> dict | None:
    """Numbered venue picker; blank keeps the current value."""
    venues = _sorted_venues(catalog.get("venues") or [])
    if not venues:
        return None
    print()
    print("Venues:")
    for index, venue in enumerate(venues, 1):
        print(f"  [{index}] {_venue_name(venue) or '?'} · id {venue.get('id')}")
    current = current_name or current_id or "not set"
    raw = _setup_ask(f"Venue number (blank = keep {current})")
    if not raw:
        for venue in venues:
            if current_id and venue.get("id") == current_id:
                return venue
            if current_name and _venue_name(venue).lower() == current_name.lower():
                return venue
        return None
    if raw.isdigit() and 1 <= int(raw) <= len(venues):
        return venues[int(raw) - 1]
    needle = raw.lower()
    for venue in venues:
        if venue.get("id") == raw or needle in _venue_name(venue).lower():
            return venue
    print(f"no venue matched {raw!r}; keeping the current value.")
    return None


def _catalog_hall_pick(
    venue: dict, current_id: str, current_name: str
) -> dict | None:
    halls = venue.get("halls") or []
    if not halls:
        return None
    print()
    print(f"Halls in {venue.get('name', '?')}:")
    for index, hall in enumerate(halls, 1):
        tier = f" · {hall['tier']}" if hall.get("tier") else ""
        print(f"  [{index}] {hall.get('name', '?')}{tier} · id {hall.get('id')}")
    current = current_name or current_id or "not set"
    raw = _setup_ask(f"Hall number (blank = keep {current})")
    if not raw:
        for hall in halls:
            if current_id and hall.get("id") == current_id:
                return hall
            if current_name and (hall.get("name") or "").lower() == current_name.lower():
                return hall
        return None
    if raw.isdigit() and 1 <= int(raw) <= len(halls):
        return halls[int(raw) - 1]
    needle = raw.lower()
    for hall in halls:
        if hall.get("id") == raw or needle in (hall.get("name") or "").lower():
            return hall
    print(f"no hall matched {raw!r}; keeping the current value.")
    return None


def run_setup() -> int:
    """Interactively write the watcher credentials/selectors into .env."""
    load_dotenv()
    path = REPO / ".env"
    current = read_env(path)

    print("Movie ticket watcher setup")
    print("Secrets are written to .env with mode 600 and are never echoed.")
    print(
        "Telegram: create a bot with @BotFather, send it /start, then get your "
        "numeric chat id from @userinfobot."
    )
    print()

    movie_url = _setup_ask(
        "Movie page URL",
        current.get("DOOM_MOVIE_URL", DEFAULT_MOVIE_URL) or DEFAULT_MOVIE_URL,
    )
    movie_slug = _setup_ask(
        "Movie slug",
        current.get("DOOM_MOVIE_SLUG")
        or movie_slug_from_url(movie_url)
        or DEFAULT_MOVIE_SLUG,
    )
    screen_format = normalize_format(
        _setup_ask("Screen format (2D only)", current.get("DOOM_FORMAT", "2D"))
    ) or "2D"
    max_seat_price = _setup_ask(
        "Max taka per seat (0 = no cap)", current.get("DOOM_MAX_SEAT_PRICE", "800")
    )
    allow_recliner = _setup_bool(
        "Allow recliner/semi-recliner seats?",
        current.get("DOOM_ALLOW_RECLINER") == "1",
    )

    venue = current.get("DOOM_VENUE", "")
    venue_id = current.get("DOOM_VENUE_ID", "")
    hall = current.get("DOOM_HALL", "")
    hall_id = current.get("DOOM_HALL_ID", "")

    catalog = load_hall_catalog()
    refresh = catalog is None or _setup_bool(
        "Refresh the venue/hall catalog from Star?", False
    )
    if refresh:
        print("Fetching venues and halls...")
        try:
            catalog = build_hall_catalog(Adapter())
            save_hall_catalog(catalog)
            print(f"wrote {HALLS_FILE}")
        except Exception as exc:  # noqa: BLE001 - setup can continue manually
            print(f"could not fetch the hall catalog: {exc}")
            catalog = load_hall_catalog()

    if catalog:
        print()
        print("Pick the exact venue and hall by number (ids go into .env).")
        picked_venue = _catalog_venue_pick(catalog, venue_id, venue)
        if picked_venue is not None:
            venue_id = picked_venue["id"]
            venue = picked_venue.get("name") or venue
            picked_hall = _catalog_hall_pick(picked_venue, hall_id, hall)
            if picked_hall is not None:
                hall_id = picked_hall["id"]
                hall = picked_hall.get("name") or hall
    else:
        print()
        print("No hall catalog available; enter names or ids manually.")
        venue = _setup_ask("Venue name", venue)
        venue_id = _setup_ask("Venue id (optional)", venue_id)
        hall = _setup_ask("Hall name", hall)
        hall_id = _setup_ask("Hall id (optional)", hall_id)

    fallback_halls = _setup_ask(
        "Fallback halls (comma-separated, priority order; blank = none)",
        current.get("DOOM_HALL_FALLBACKS", ""),
    )
    fallback_info = _setup_ask(
        "Info-only halls (comma-separated, never auto-buy; e.g. other cities)",
        current.get("DOOM_HALL_FALLBACK_INFO", ""),
    )

    pin_show = _setup_bool(
        "Pin one specific show URL (usually no)?",
        current.get("DOOM_PIN_SHOW") == "1",
    )
    show_url = current.get("DOOM_SHOW_URL", "")
    show_id = current.get("DOOM_SHOW_ID", "")
    if pin_show:
        show_url = _setup_ask("Show URL (/shows/<id>/seats)", show_url)
        show_id = show_id_from_url(show_url) or show_id
        if not show_id:
            print("warning: that URL did not contain a show id; pinning is off.")
            pin_show = False
    else:
        # Drop a stale id so it can never override slug discovery.
        show_url = ""
        show_id = ""

    show_date = _setup_ask(
        "Date YYYY-MM-DD (blank = first day)", current.get("DOOM_DATE", "")
    )
    show_time = _setup_ask("Time HH:MM (blank = any)", current.get("DOOM_TIME", ""))
    quantity = _setup_ask(
        "Seats per block", current.get("DOOM_QUANTITY", "2")
    )
    phone = _setup_ask("Booking phone", current.get("DOOM_PHONE", ""))
    cookies = _setup_ask(
        "Cookies file",
        current.get(
            "DOOM_COOKIES",
            "cookies.txt" if (REPO / "cookies.txt").exists() else "",
        ),
    )
    token = _setup_ask(
        "Telegram bot token", current.get("DOOM_TG_TOKEN", ""), secret=True
    )
    chat = _setup_ask("Telegram chat id", current.get("DOOM_TG_CHAT_ID", ""))
    resend = _setup_ask(
        "Telegram reminder seconds", current.get("DOOM_TG_RESEND", "60")
    )
    max_minutes = _setup_ask(
        "Stop reminding after N minutes (0 = until /ok)",
        current.get("DOOM_TG_MAX_MINUTES", "0"),
    )

    watch_default = bool(token and chat) or current.get("DOOM_WATCH") == "1"
    watch = _setup_bool("Keep re-sending the link until /ok?", watch_default)
    arm = _setup_bool(
        "Arm the bot to actually hold seats?", current.get("DOOM_ARM") == "1"
    )
    terms = _setup_bool(
        "Accept the Star checkout terms?",
        current.get("DOOM_ACCEPT_TERMS") == "1",
    )
    open_browser = _setup_bool(
        "Open the payment link on this machine?",
        current.get("DOOM_OPEN_BROWSER", "0") == "1",
    )

    values = {
        "DOOM_MOVIE_URL": movie_url,
        "DOOM_MOVIE_SLUG": movie_slug,
        "DOOM_FORMAT": screen_format,
        "DOOM_MAX_SEAT_PRICE": max_seat_price,
        "DOOM_ALLOW_RECLINER": "1" if allow_recliner else "0",
        "DOOM_PIN_SHOW": "1" if pin_show else "0",
        "DOOM_SHOW_URL": show_url,
        "DOOM_SHOW_ID": show_id,
        "DOOM_VENUE_ID": venue_id,
        "DOOM_HALL_ID": hall_id,
        "DOOM_HALL_FALLBACKS": fallback_halls,
        "DOOM_HALL_FALLBACK_INFO": fallback_info,
        "DOOM_DATE": show_date,
        "DOOM_TIME": show_time,
        "DOOM_QUANTITY": quantity,
        "DOOM_PHONE": phone,
        "DOOM_COOKIES": cookies,
        "DOOM_TG_TOKEN": token,
        "DOOM_TG_CHAT_ID": chat,
        "DOOM_TG_RESEND": resend,
        "DOOM_TG_MAX_MINUTES": max_minutes,
        "DOOM_WATCH": "1" if watch else "0",
        "DOOM_ARM": "1" if arm else "0",
        "DOOM_ACCEPT_TERMS": "1" if terms else "0",
        "DOOM_OPEN_BROWSER": "1" if open_browser else "0",
    }
    # Names are display-only and come from the URL/catalog.  Keep them in .env
    # only for legacy name-only selectors (no id configured); otherwise remove
    # stale values so a URL change cannot leave an old name behind.
    obsolete = ["DOOM_MOVIE"]
    if venue_id:
        obsolete.append("DOOM_VENUE")
    elif venue:
        values["DOOM_VENUE"] = venue
    if hall_id:
        obsolete.append("DOOM_HALL")
    elif hall:
        values["DOOM_HALL"] = hall
    defaults = {
        "DOOM_INTERVAL": "1",
        "DOOM_TOP": "5",
        "DOOM_IDEAL": "0.65",
        "DOOM_MIN_ROW": "0.0",
        "DOOM_MAX_ROW": "1.0",
        "DOOM_WHEELCHAIR": "0",
        "DOOM_UNIFORM_KIND": "1",
        "DOOM_EXTEND": "1",
        "DOOM_EXTEND_BEFORE": "45",
        "DOOM_STATUS_POLL": "30",
        "DOOM_JITTER": "0.2",
        "DOOM_TG_POLL": "2",
        "DOOM_TG_START": "1",
        "DOOM_PAY_WAIT": "0",
        "DOOM_POLL": "5",
        "DOOM_MAX_WAIT": "0",
        "DOOM_PSP": "sslcommerz",
        "DOOM_ORG_ID": DEFAULT_ORG,
    }
    for key, value in defaults.items():
        if key not in current and key not in values:
            values[key] = value

    set_values(path, values)
    if obsolete:
        remove_keys(path, obsolete)
    print(f"\nwrote {path} (mode 600); credentials were not printed.")

    if phone and normalize_phone(phone) is None:
        print("warning: phone does not look like 01XXXXXXXXX.")
    try:
        float(max_seat_price)
    except ValueError:
        print("warning: max seat price is not a number; 800 will be used.")
    if screen_format != "2D":
        print(
            f"warning: DOOM_FORMAT={screen_format}; the watcher will look for "
            "that format. Set 2D for the normal ticket."
        )
    if not movie_slug:
        print("warning: no movie slug; the watcher will fall back to the title.")
    if not pin_show and not ((venue_id or venue) and (hall_id or hall)):
        print(
            "warning: no venue/hall selected; arming will refuse until you "
            "pick one with --setup."
        )
    if arm and not terms:
        print("warning: DOOM_ARM=1 but terms are not accepted; runs will stop.")
    if watch and not arm:
        print("note: DOOM_WATCH=1 only holds seats when DOOM_ARM=1 is also set.")

    if token and chat and _setup_bool("\nSend a Telegram test now?", True):
        try:
            bot = TelegramBot(token, chat)
            me = bot.me()
            bot.send(
                "Ticket watcher setup is working. "
                "This chat will receive seat holds and payment links."
            )
            print(f"telegram: connected as @{me.get('username', '?')}; test sent.")
        except (TelegramError, ValueError) as exc:
            print(f"telegram test failed: {exc}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.halls:
        return run_halls()
    if args.setup:
        return run_setup()

    load_dotenv()
    cfg = Config.from_env()
    _apply_args(cfg, args)

    if cfg.quantity < 1:
        print("quantity must be at least 1")
        return 2
    if cfg.top < 1:
        print("top must be at least 1")
        return 2

    if cfg.phone:
        phone = normalize_phone(cfg.phone)
        if phone is None:
            print("phone must be a Bangladeshi mobile, e.g. 01712345678")
            return 2
        cfg.phone = phone
        os.environ["CINE_PHONE"] = phone

    if cfg.cookies:
        os.environ["CINE_COOKIE_FILE"] = str(Path(cfg.cookies).expanduser())
    elif not os.environ.get("CINE_COOKIE_FILE"):
        local = REPO / "cookies.txt"
        if local.exists():
            os.environ["CINE_COOKIE_FILE"] = str(local)

    if cfg.arm:
        if not cfg.accept_terms:
            print(
                "refusing to auto-pay without an explicit terms confirmation.\n"
                "Read the checkout terms on starcineplex.com, then set "
                "DOOM_ACCEPT_TERMS=1 or pass --accept-terms."
            )
            return 2
        if not cfg.phone:
            print(
                "phone needed for payment: set DOOM_PHONE (or CINE_PHONE) "
                "or pass --phone 01XXXXXXXXX"
            )
            return 2
        if cfg.pin_show and not cfg.show_id:
            print(
                "DOOM_PIN_SHOW=1 but no show id was found; set DOOM_SHOW_URL "
                "or DOOM_SHOW_ID, or turn pinning off to use slug discovery."
            )
            return 2
        if not cfg.pinned:
            if not (cfg.venue_id or cfg.venue) or not (cfg.hall_id or cfg.hall):
                print(
                    "to avoid buying at the wrong branch, pick a venue and hall "
                    "first.\nRun `python3 doom.py --halls` to list numbered "
                    "venues/halls, then `python3 doom.py --setup`, or set "
                    "DOOM_VENUE_ID and DOOM_HALL_ID in .env."
                )
                return 2
            if not (cfg.movie_slug or cfg.movie):
                print("set DOOM_MOVIE_URL/DOOM_MOVIE_SLUG (or DOOM_MOVIE) first.")
                return 2
            if not (cfg.venue_id and cfg.hall_id):
                print(
                    "note: using venue/hall names; exact ids from --halls are "
                    "safer when Star adds a branch."
                )
        if cfg.watch and not (cfg.tg_token and cfg.tg_chat):
            print(
                "watch mode needs Telegram: run `python3 doom.py --setup` "
                "or set DOOM_TG_TOKEN and DOOM_TG_CHAT_ID."
            )
            return 2

    adapter = Adapter()
    booking = FastBooking(psp=cfg.psp, org_id=cfg.org_id)

    # Public terms/PSP prefetch only.  No token, no cookies, no account call.
    try:
        booking.warm_public()
    except Exception as exc:  # noqa: BLE001 - this is only an optimization
        print(f"warm-up warning: {exc}")

    if cfg.arm and not booking.auth.cookie_path.exists():
        print(
            f"login needed: no cookie file at {booking.auth.cookie_path}\n"
            "Put a fresh browser export there (or set DOOM_COOKIES / "
            "CINE_COOKIE_FILE).  The watcher will not sign in until seats appear."
        )
        return 2

    finder = None if cfg.pinned else ShowFinder(adapter, cfg)
    if finder is not None:
        try:
            finder.warm()
        except Exception as exc:  # noqa: BLE001 - retried by find()
            print(f"catalog warning: {exc}")

    bot = _make_bot(cfg)
    if args.tg_test:
        if bot is None:
            print("set DOOM_TG_TOKEN and DOOM_TG_CHAT_ID first (or run --setup)")
            return 2
        try:
            me = bot.me()
            bot.send("Ticket watcher test: Telegram is configured.")
            print(f"telegram: connected as @{me.get('username', '?')}; test sent.")
            return 0
        except TelegramError as exc:
            print(f"telegram: {exc}")
            return 2

    print(f"target: {cfg.target}")
    if cfg.watch and not args.dry_run and not args.once:
        if bot is None:
            print(
                "watch mode needs valid Telegram credentials; "
                "run `python3 doom.py --setup`."
            )
            return 2
        print("watch: anonymous availability polling; account used only on a hit.")
        if cfg.arm:
            print("armed: a lockable block will be held immediately.")
        return watch_loop(adapter, booking, finder, cfg, bot)

    started = time.monotonic()
    deadline = started + cfg.max_wait if cfg.max_wait > 0 else None
    reporter = Reporter()
    attempt = 0

    while True:
        attempt += 1
        try:
            hit = scan(adapter, booking, finder, cfg, reporter)
        except SessionExpired as exc:
            print(f"login needed: {exc}")
            return 2
        except Exception as exc:  # noqa: BLE001
            if cfg.pinned and attempt == 1:
                print(f"could not read show {cfg.show_id}: {exc}")
                return 2
            reporter.say(f"poll failed: {str(exc)[:200]}")
            hit = None

        if hit is not None:
            if hit.reservation is None:
                _print_dry(hit, cfg)
                return 0
            return _finish(hit, cfg, started, bot)

        if args.once or not cfg.arm:
            print(f"no matching {cfg.movie or cfg.movie_slug} seats right now.")
            return 1

        if deadline is not None and time.monotonic() >= deadline:
            print(f"timed out after {cfg.max_wait:.0f}s without a seat.")
            return 1

        time.sleep(_sleep_interval(cfg))


def watch_main(argv: list[str] | None = None) -> int:
    """Entry point for ``doom_watch.py``: always add --watch."""
    args = list(sys.argv[1:] if argv is None else argv)
    if "--watch" not in args:
        args.insert(0, "--watch")
    return main(args)


if __name__ == "__main__":
    raise SystemExit(main())
