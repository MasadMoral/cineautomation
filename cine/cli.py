"""Command line entry points: ``demo``, ``pick``, ``watch``."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import time
from pathlib import Path

from .adapters.base import Showtime
from .adapters.mock import MockAdapter, build_hall
from .auth import CookieAuth, Credentials, SessionExpired
from .booking import MockBooking, PaymentMethod, PaymentUnavailable
from .models import SeatMap, SeatStatus
from .notify import notify
from .ranking import RankingConfig, SeatBlock, pick_best_blocks

PREFIX = "      "  # aligns the ruler with the seat grid
GLYPHS = {
    SeatStatus.AVAILABLE: ".",
    SeatStatus.TAKEN: "#",
    SeatStatus.BROKEN: "x",
    SeatStatus.BLOCKED: " ",
    SeatStatus.WHEELCHAIR: "W",
    SeatStatus.COMPANION: "c",
}


def render(seat_map: SeatMap, highlight: SeatBlock | None = None) -> str:
    hl = set(highlight.ids) if highlight else set()
    top = PREFIX + "".join(
        str(c // 10) if c % 10 == 0 else " " for c in range(1, seat_map.max_col + 1)
    )
    bottom = PREFIX + "".join(str(c % 10) for c in range(1, seat_map.max_col + 1))

    lines = ["", PREFIX + "SCREEN", top, bottom]
    for row in seat_map.rows:
        by_col = {s.col: s for s in row.seats}
        cells = []
        for c in range(1, seat_map.max_col + 1):
            seat = by_col.get(c)
            if seat is None:
                cells.append(" ")
            elif seat.id in hl:
                cells.append("O")
            else:
                cells.append(GLYPHS.get(seat.status, "?"))
        lines.append(f"  {row.label:>2}  " + "".join(cells))
    return "\n".join(lines)


def _config(args) -> RankingConfig:
    return RankingConfig(
        ideal_row_ratio=args.ideal,
        min_row_ratio=args.min_row,
        max_row_ratio=args.max_row,
        allow_wheelchair=args.wheelchair,
    )


def _report(seat_map: SeatMap, blocks: list[SeatBlock], quantity: int, as_ids: bool) -> int:
    if as_ids:
        if blocks:
            print(",".join(blocks[0].ids))
        return 0 if blocks else 1

    print(render(seat_map, blocks[0] if blocks else None))
    print()
    if not blocks:
        print(f"No contiguous block of {quantity} seats is currently available.")
        return 1

    print(f"Best blocks for {quantity} seat(s):")
    for i, block in enumerate(blocks, 1):
        print(f"  {i}. {block.describe():<52} score={block.score:.3f}")
    return 0


def cmd_demo(args) -> int:
    seat_map = build_hall(seed=args.seed)
    blocks = pick_best_blocks(seat_map, args.quantity, _config(args), limit=args.top)
    return _report(seat_map, blocks, args.quantity, args.ids)


def cmd_pick(args) -> int:
    data = json.loads(Path(args.file).read_text())
    seat_map = SeatMap.from_dict(data)
    blocks = pick_best_blocks(seat_map, args.quantity, _config(args), limit=args.top)
    return _report(seat_map, blocks, args.quantity, args.ids)


def _apply_cookie_env(args) -> None:
    path = getattr(args, "cookies", None)
    if path:
        os.environ["CINE_COOKIE_FILE"] = str(Path(path).expanduser())


def _select(shows: list[Showtime], args) -> list[Showtime]:
    out = []
    for show in shows:
        if args.venue and args.venue.lower() not in (show.venue or "").lower():
            continue
        if args.hall and args.hall.lower() not in show.hall.lower():
            continue
        if args.time and show.starts_at.strftime("%H:%M") != args.time:
            continue
        out.append(show)
    return out


def cmd_watch(args) -> int:
    _apply_cookie_env(args)
    adapter, _, _ = _wire(args.adapter)
    config = _config(args)
    last: dict[str, str] = {}

    while True:
        try:
            shows = _select(
                adapter.list_showtimes(movie=args.movie, date=args.date), args
            )
            if not shows:
                print("no matching showtimes", flush=True)
            for show in shows:
                seat_map = adapter.seat_map(show)
                blocks = pick_best_blocks(seat_map, args.quantity, config, limit=1)
                if blocks:
                    message = f"{show} · {blocks[0].describe()}"
                    if message != last.get(show.id):
                        print(message, flush=True)
                        notify("Seats available", message)
                        last[show.id] = message
                elif seat_map.meta.get("online_sales_open") is False:
                    print(f"closed · {show}", flush=True)
                else:
                    print(
                        f"waiting · {show} · no block of {args.quantity}", flush=True
                    )
        except Exception as exc:  # keep polling through transient failures
            print(f"poll failed: {exc}", flush=True)

        if args.once:
            return 0
        time.sleep(args.interval)


def cmd_auth(args) -> int:
    _apply_cookie_env(args)
    auth = CookieAuth(Path(args.cookies).expanduser()) if args.cookies else CookieAuth()
    try:
        info = auth.check()
    except SessionExpired as exc:
        print(exc)
        return 2

    print(f"cookie file : {info['cookie_file']}")
    print(f"account     : {info.get('email') or info.get('subject') or 'unknown'}")
    expires = info.get("expires_at")
    if expires:
        print(f"api token   : valid until {expires:%Y-%m-%d %H:%M:%S %Z}")
    else:
        print("api token   : valid (no exp claim)")
    return 0


def _wire(name: str):
    """Return (adapter, booking, login) for an adapter name.

    A real site is a module ``cine/adapters/<name>.py`` exposing ``Adapter()``,
    ``Booking()`` and an optional ``LOGIN`` object with ``login(session, creds)``.
    """
    if name == "mock":
        return MockAdapter(vary=True), MockBooking(), None

    try:
        module = importlib.import_module(f"cine.adapters.{name}")
    except ModuleNotFoundError:
        raise SystemExit(
            f"no adapter named {name!r}. Add cine/adapters/{name}.py exposing:\n"
            "  Adapter()  -> CinemaAdapter\n"
            "  Booking()  -> BookingFlow\n"
            "  LOGIN      -> optional FormLogin (needs CINE_EMAIL / CINE_PASSWORD)"
        )
    return module.Adapter(), module.Booking(), getattr(module, "LOGIN", None)


def _await_payment(booking, reservation, deadline: float, poll: int) -> str:
    last = None
    while time.time() < deadline:
        if reservation.status != last:
            print(f"status: {reservation.status}", flush=True)
            last = reservation.status
        if reservation.is_final:
            return reservation.status
        time.sleep(poll)
        reservation = booking.poll(reservation)
    return "timeout"


def _release(booking, reservation) -> None:
    if not hasattr(booking, "release"):
        return
    try:
        booking.release(reservation)
        print("held seats released")
    except Exception as exc:  # noqa: BLE001 - best effort cleanup
        print(f"could not release seats: {exc}")


def cmd_buy(args) -> int:
    _apply_cookie_env(args)
    adapter, booking, login = _wire(args.adapter)

    if login is not None:
        if not hasattr(adapter, "http"):
            print("adapter has no .http session to log into")
            return 2
        try:
            credentials = Credentials.from_env()
        except SystemExit as exc:
            print(exc)
            return 2
        login.login(adapter.http, credentials)
        print("logged in")

    if getattr(args, "phone", None):
        os.environ["CINE_PHONE"] = args.phone
        if hasattr(booking, "phone"):
            booking.phone = args.phone

    kind = args.pay.replace("-", "_")
    try:
        method = PaymentMethod(kind, token=os.environ.get("CINE_CARD_TOKEN"))
    except ValueError as exc:
        print(f"payment config error: {exc}")
        return 2
    config = _config(args)
    deadline = time.time() + args.wait

    while True:
        shows = _select(
            adapter.list_showtimes(movie=args.movie, date=args.date), args
        )
        for show in shows:
            seat_map = adapter.seat_map(show)
            if seat_map.meta.get("online_sales_open") is False:
                print(f"online sales closed: {show}")
                continue
            blocks = pick_best_blocks(seat_map, args.quantity, config, limit=1)
            if not blocks:
                continue

            block = blocks[0]
            print(f"show  : {show}")
            print(f"seats : {', '.join(block.ids)}  ({block.describe()})")

            if not args.yes:
                print("dry run: add --yes to hold the seats and start payment")
                return 0

            if not getattr(booking, "supports_payment", True):
                print(
                    "this adapter can find and hold seats, but checkout/payment is "
                    "not wired yet; complete the purchase on the site"
                )
                return 2

            if hasattr(booking, "signed_in") and not booking.signed_in():
                print(
                    "login needed: put a fresh browser export in cookies.txt "
                    "before holding seats"
                )
                return 2
            if hasattr(booking, "phone") and not (
                booking.phone or os.environ.get("CINE_PHONE")
            ):
                print("phone needed: pass --phone 01XXXXXXXXX before holding seats")
                return 2

            reservation = None
            try:
                reservation = booking.reserve(show, block.ids)
                if hasattr(booking, "extend"):
                    reservation = booking.extend(reservation)
            except SessionExpired as exc:
                print(f"login needed: {exc}")
                return 2
            except PaymentUnavailable as exc:
                print(f"could not hold: {exc}")
                if reservation is not None:
                    _release(booking, reservation)
                return 1
            expiry = (
                reservation.expires_at.astimezone().strftime("%H:%M:%S")
                if reservation.expires_at
                else "?"
            )
            print(
                f"held  : {reservation.order_id} · {reservation.total or '?'} "
                f"· expires {expiry}"
            )

            try:
                reservation = booking.pay(reservation, method)
            except PaymentUnavailable as exc:
                print(f"payment unavailable: {exc}")
                _release(booking, reservation)
                return 1
            if reservation.payment_url:
                print(f"pay   : {reservation.payment_url}")
                print("        open it on your phone now; the hold is time-limited")

            status = _await_payment(booking, reservation, deadline, args.poll)
            if status == "paid":
                notify(
                    "Ticket confirmed",
                    f"{show} · {', '.join(reservation.seats)}",
                )
                return 0

            print(f"order ended: {status}")
            if args.once:
                return 1
            break  # retry the whole availability loop

        if args.once:
            print(f"no showtime with {args.quantity} adjacent seats right now")
            return 1
        time.sleep(args.interval)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-q", "--quantity", type=int, default=2, help="seats wanted in one block")
    common.add_argument("--top", type=int, default=5, help="how many candidate blocks to show")
    common.add_argument("--ideal", type=float, default=0.65, help="ideal row depth, 0=front 1=back")
    common.add_argument("--min-row", type=float, default=0.0, help="skip rows in front of this ratio")
    common.add_argument("--max-row", type=float, default=1.0, help="skip rows behind this ratio")
    common.add_argument("--wheelchair", action="store_true", help="allow wheelchair spaces")
    common.add_argument("--ids", action="store_true", help="print only seat ids of the best block")

    parser = argparse.ArgumentParser(
        prog="cine", description="Pick the best available block of cinema seats."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", parents=[common], help="run against a synthetic hall")
    demo.add_argument("--seed", type=int, default=7)
    demo.set_defaults(func=cmd_demo)

    pick = sub.add_parser("pick", parents=[common], help="rank seats from a seat-map JSON file")
    pick.add_argument("--file", required=True, help="JSON: {rows:[{label,seats:[{col,status,kind}]}]}")
    pick.set_defaults(func=cmd_pick)

    watch = sub.add_parser("watch", parents=[common], help="poll for seats and notify")
    watch.add_argument("--adapter", default="mock")
    watch.add_argument("--movie")
    watch.add_argument("--venue", help="substring of the venue/branch name")
    watch.add_argument("--hall")
    watch.add_argument("--date", help="ISO date, e.g. 2026-12-06")
    watch.add_argument("--time", help="showtime as HH:MM, e.g. 19:15")
    watch.add_argument("--cookies", help="path to an exported cookies.txt")
    watch.add_argument("--interval", type=int, default=60, help="seconds between polls")
    watch.add_argument("--once", action="store_true", help="single poll, then exit")
    watch.set_defaults(func=cmd_watch)

    buy = sub.add_parser("buy", parents=[common], help="hold seats and run the payment flow")
    buy.add_argument("--adapter", default="mock")
    buy.add_argument("--movie")
    buy.add_argument("--venue", help="substring of the venue/branch name")
    buy.add_argument("--hall")
    buy.add_argument("--date", help="ISO date, e.g. 2026-12-06")
    buy.add_argument("--time", help="showtime as HH:MM, e.g. 19:15")
    buy.add_argument("--cookies", help="path to an exported cookies.txt")
    buy.add_argument("--phone", help="mobile number for the booking (or set CINE_PHONE)")
    buy.add_argument("--yes", action="store_true", help="actually hold seats and pay")
    buy.add_argument(
        "--pay",
        choices=["handoff", "saved-card", "wallet"],
        default="handoff",
        help="handoff/wallet send you the gateway link; saved-card uses CINE_CARD_TOKEN",
    )
    buy.add_argument("--wait", type=int, default=600, help="seconds to wait for payment")
    buy.add_argument("--poll", type=int, default=5, help="seconds between order status checks")
    buy.add_argument("--interval", type=int, default=30, help="seconds between availability retries")
    buy.add_argument("--once", action="store_true", help="single attempt, then exit")
    buy.set_defaults(func=cmd_buy)

    auth = sub.add_parser("auth", help="check the imported browser session")
    auth.add_argument("--adapter", default="star")
    auth.add_argument("--cookies", help="path to an exported cookies.txt")
    auth.set_defaults(func=cmd_auth)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "quantity", 1) < 1:
        print("quantity must be at least 1")
        return 2
    return args.func(args)
