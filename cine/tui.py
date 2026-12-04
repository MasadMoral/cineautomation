"""Interactive terminal UI: browse -> pick hall/show -> quantity -> best seats."""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from .adapters.base import Showtime
from .auth import CookieAuth, SessionExpired
from .booking import PaymentMethod, PaymentUnavailable
from .cli import _wire, render
from .ranking import RankingConfig, SeatBlock, pick_best_blocks

BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
CYAN = "\033[36m"
RESET = "\033[0m"
CLEAR = "\033[2J\033[H"


class Back(Exception):
    """User pressed b: rewind a step."""


class Quit(Exception):
    """User pressed q: leave."""


def _screen() -> None:
    sys.stdout.write(CLEAR)
    sys.stdout.flush()


def _header(title: str, note: str | None = None) -> None:
    _screen()
    print(f"{BOLD}{title}{RESET}")
    print(f"{DIM}{'-' * min(len(title), 64)}{RESET}")
    if note:
        print(f"{DIM}{note}{RESET}")
    print()


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError as exc:  # no stdin
        raise Quit from exc


def _choose(title: str, items: list[str], note: str | None = None) -> int:
    _header(title, note)
    for i, item in enumerate(items, 1):
        print(f"  {i:>2}. {item}")
    print()
    while True:
        raw = _ask(f"Choose 1-{len(items)} [b=back, q=quit]: ").lower()
        if raw in ("q", "quit"):
            raise Quit
        if raw in ("b", "back"):
            raise Back
        if raw.isdigit() and 1 <= int(raw) <= len(items):
            return int(raw) - 1
        print(f"  {RED}not a valid choice{RESET}")


def _ask_quantity(max_seats: int = 10) -> int:
    while True:
        raw = _ask(f"How many seats? (1-{max_seats}) [b=back, q=quit]: ").lower()
        if raw in ("q", "quit"):
            raise Quit
        if raw in ("b", "back"):
            raise Back
        if raw.isdigit() and 1 <= int(raw) <= max_seats:
            return int(raw)
        print(f"  {RED}enter a number from 1 to {max_seats}{RESET}")


def _yes(prompt: str, default: bool = False) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    raw = _ask(f"{prompt} {suffix}: ").lower()
    if raw in ("q", "quit"):
        raise Quit
    if raw in ("b", "back"):
        raise Back
    if not raw:
        return default
    return raw in ("y", "yes")


def _seat_key(seat_id: str) -> tuple[str, int]:
    match = re.search(r"(\d+)$", seat_id)
    if not match:
        return seat_id, 0
    return seat_id[: match.start()], int(match.group(1))


def _seat_ids(ids: list[str]) -> str:
    """Star reverses its column axis, so labels can arrive as K10, K9."""
    return ", ".join(sorted(ids, key=_seat_key))


def _clock(moment) -> str:
    """Format an API timestamp in the machine's local timezone."""
    return moment.astimezone().strftime("%H:%M:%S") if moment else "?"


def _fmt_show(show: Showtime, with_date: bool) -> str:
    when = f"{show.starts_at:%a %d %b %H:%M}" if with_date else f"{show.starts_at:%H:%M}"
    bits = [f"{when:<17}", f"{show.hall:<18}"]
    if show.format:
        bits.append(f"{show.format:<4}")
    if show.price:
        bits.append(f"{show.price:<11}")
    if show.seats_left is not None:
        bits.append(f"{show.seats_left:>3} left")
    if not show.bookable:
        bits.append(f"{YELLOW}not bookable{RESET}")
    return " ".join(bits)


def _load_shows(adapter, movie: str | None) -> list[Showtime]:
    shows = adapter.list_showtimes(movie=movie)
    now = datetime.now()
    shows = [s for s in shows if s.starts_at >= now - timedelta(minutes=10)]
    return [s for s in shows if s.venue]


def _pick_movie(adapter, shows: list[Showtime], movie: str | None) -> str:
    by_movie: dict[str, list[Showtime]] = defaultdict(list)
    for show in shows:
        by_movie[show.movie].append(show)

    titles = sorted(by_movie, key=lambda t: min(s.starts_at for s in by_movie[t]))
    if movie and len(titles) == 1:
        return titles[0]

    rows = [
        f"{title}  {DIM}({len(by_movie[title])} shows){RESET}" for title in titles
    ]
    return titles[_choose("Now showing", rows, note="Pick a movie.")]


def _pick_venue(shows: list[Showtime]) -> str:
    by_venue: dict[str, list[Showtime]] = defaultdict(list)
    for show in shows:
        by_venue[show.venue or ""].append(show)
    venues = sorted(by_venue)
    rows = [f"{v}  {DIM}({len(by_venue[v])} shows){RESET}" for v in venues]
    return venues[_choose("Branches", rows, note="Pick a venue.")]


def _pick_show(shows: list[Showtime]) -> Showtime:
    shows = sorted(shows, key=lambda s: s.starts_at)
    multi_date = len({s.starts_at.date() for s in shows}) > 1
    rows = [_fmt_show(s, multi_date) for s in shows]
    note = "Pick a hall and time.  b goes back."
    return shows[_choose("Halls & showtimes", rows, note=note)]


def _pick_seats(
    adapter,
    show: Showtime,
    quantity: int,
    config: RankingConfig,
) -> SeatBlock:
    seat_map = adapter.seat_map(show)
    if seat_map.meta.get("online_sales_open") is False:
        print(f"{YELLOW}online sales are currently closed for this show{RESET}")

    blocks = pick_best_blocks(seat_map, quantity, config, limit=5)
    _header(
        f"{show.movie}",
        f"{show.hall} · {show.venue} · {show.starts_at:%a %d %b %H:%M} · "
        f"{quantity} seat(s)",
    )
    if not blocks:
        print(render(seat_map))
        print(
            f"\n{RED}No block of {quantity} adjacent seats is available.{RESET}\n"
            "Try fewer seats, or a different showtime."
        )
        _ask("Press enter for another showtime...")
        raise Back

    print(render(seat_map, blocks[0]))
    print()
    for i, block in enumerate(blocks, 1):
        tag = f"{GREEN}best{RESET} " if i == 1 else ""
        print(f"  {i}. {tag}{block.describe()}")
        print(f"     {DIM}{_seat_ids(block.ids)}{RESET}")

    if len(blocks) == 1:
        _ask("\nPress enter to continue...")
        return blocks[0]

    while True:
        raw = _ask(f"\nUse which block? 1-{len(blocks)} [1]: ").lower()
        if raw in ("q", "quit"):
            raise Quit
        if raw in ("b", "back"):
            raise Back
        if not raw:
            return blocks[0]
        if raw.isdigit() and 1 <= int(raw) <= len(blocks):
            return blocks[int(raw) - 1]
        print(f"  {RED}not a valid choice{RESET}")


def _explain_http(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            code = response.json().get("code")
        except Exception:  # noqa: BLE001 - body may not be JSON
            code = None
        if code == "TOKEN_ORG_MISMATCH":
            return (
                "the seat-lock API rejected this session with TOKEN_ORG_MISMATCH.\n"
                "Your login is valid, but that endpoint wants an org-scoped token\n"
                "the website gets server-side. This is the current ceiling."
            )
        if response.status_code in (401, 403):
            return f"not authorised ({response.status_code}); re-export your cookies."
    return str(exc)


def _ask_phone() -> str:
    default = os.environ.get("CINE_PHONE", "").strip()
    hint = f" [{default}]" if default else ""
    while True:
        raw = _ask(f"Phone for the booking{hint}: ").lower()
        if raw in ("q", "quit"):
            raise Quit
        if raw in ("b", "back"):
            raise Back
        value = raw or default
        digits = re.sub(r"\D", "", value)
        if digits.startswith("880"):
            digits = "0" + digits[3:]
        if re.fullmatch(r"01[3-9]\d{8}", digits):
            return digits
        print(f"  {RED}use a Bangladeshi mobile number, e.g. 01712345678{RESET}")


def _release(booking, reservation) -> None:
    if hasattr(booking, "release"):
        try:
            booking.release(reservation)
            print(f"{DIM}seats released{RESET}")
        except Exception:  # noqa: BLE001 - cleanup is best effort
            pass


def _cancel(booking, reservation) -> None:
    if hasattr(booking, "cancel_payment"):
        try:
            booking.cancel_payment(reservation)
        except Exception:  # noqa: BLE001
            pass
    _release(booking, reservation)


def _hold_and_pay(booking, show: Showtime, block: SeatBlock, phone: str) -> None:
    if hasattr(booking, "signed_in") and not booking.signed_in():
        print(
            f"\n{RED}login needed for checkout.{RESET} Put a fresh browser export "
            "in cookies.txt (or pass --cookies), then try again. Nothing was held."
        )
        return

    print(f"\n{BOLD}Holding seats...{RESET}")
    try:
        reservation = booking.reserve(show, block.ids)
    except SessionExpired as exc:
        print(f"{RED}login needed:{RESET} {exc}")
        return
    except Exception as exc:  # noqa: BLE001 - report and keep the UI alive
        print(f"{RED}could not hold:{RESET} {_explain_http(exc)}")
        return

    expiry = _clock(reservation.expires_at)
    print(
        f"{GREEN}held{RESET} {_seat_ids(reservation.seats)} "
        f"until {expiry} (hold {reservation.order_id})"
    )

    if "signed_in" in reservation.raw and not reservation.raw["signed_in"]:
        print(
            f"\n{RED}checkout needs your account.{RESET} The seats are held, but "
            "payment cannot start without cookies.txt.\n"
            "Log in, export cookies into cookies.txt, then run again."
        )
        _release(booking, reservation)
        return

    if hasattr(booking, "extend"):
        try:
            reservation = booking.extend(reservation)
            if reservation.expires_at:
                print(f"{DIM}hold extended to {_clock(reservation.expires_at)}{RESET}")
        except PaymentUnavailable as exc:
            print(f"{RED}could not extend the hold:{RESET} {exc}")
            _release(booking, reservation)
            return

    try:
        if not _yes("Accept the Star Cineplex checkout terms?", default=False):
            _release(booking, reservation)
            return

        booking.phone = phone
        try:
            reservation = booking.pay(reservation, PaymentMethod("handoff"))
        except PaymentUnavailable as exc:
            print(f"\n{YELLOW}payment:{RESET} {exc}")
            _cancel(booking, reservation)
            return
        except SessionExpired as exc:
            print(f"\n{RED}login needed:{RESET} {exc}")
            _release(booking, reservation)
            return
    except (Back, Quit):
        if not reservation.payment_url:
            _release(booking, reservation)
        raise

    print(f"\n{BOLD}{GREEN}Payment link ready.{RESET}")
    print(f"  order  {reservation.order_id}")
    if reservation.total:
        print(f"  total  {reservation.total}")
    if reservation.payment_url:
        print(f"  pay    {reservation.payment_url}")
    if reservation.expires_at:
        print(f"  hold   until {_clock(reservation.expires_at)}")
    print(
        f"{DIM}Card details, OTP and 3-D Secure stay in the browser.\n"
        "The seats release automatically when the hold expires.{RESET}"
    )

    if reservation.payment_url and sys.stdin.isatty():
        if _yes("\nOpen the payment page now?", default=True):
            import webbrowser

            webbrowser.open(reservation.payment_url)
            print(f"{DIM}opened in your browser{RESET}")

    raw = _ask(
        "\nPress enter after paying to check the order, "
        "or 'c' to cancel and release: "
    ).lower()
    if raw in ("c", "cancel"):
        _cancel(booking, reservation)
        return
    if hasattr(booking, "poll"):
        try:
            reservation = booking.poll(reservation)
        except Exception:  # noqa: BLE001
            pass
        print(f"order status: {BOLD}{reservation.status}{RESET}")
        if reservation.status != "paid":
            print(
                f"{YELLOW}still pending.{RESET} Finish it in the browser; "
                "the seats release when the hold timer ends."
            )
        else:
            print(f"{GREEN}paid - check your email for the ticket.{RESET}")


def _flow(
    adapter,
    booking,
    movie_filter: str | None,
    config: RankingConfig,
    hold: bool,
) -> None:
    shows = _load_shows(adapter, movie_filter)
    if not shows:
        _header("No shows")
        print(f"No upcoming shows found{f' for {movie_filter!r}' if movie_filter else ''}.")
        _ask("Press enter to quit...")
        raise Quit

    movie = _pick_movie(adapter, shows, movie_filter)
    shows = [s for s in shows if s.movie == movie]

    venue = _pick_venue(shows)
    shows = [s for s in shows if (s.venue or "") == venue]

    show = _pick_show(shows)
    quantity = _ask_quantity()
    block = _pick_seats(adapter, show, quantity, config)

    _header("Ready", f"{show.movie} · {show.hall}")
    print(f"  when   {show.starts_at:%a %d %b %Y, %H:%M}")
    print(f"  where  {show.venue} · {show.hall}")
    print(f"  seats  {BOLD}{_seat_ids(block.ids)}{RESET}  ({block.describe()})")
    print(f"  link   {show.url}")
    print()

    if not _yes("Hold these seats with your account?", default=False):
        raise Back

    if not hold:
        print(
            f"\n{YELLOW}Note:{RESET} this was a dry run. "
            "Re-run with --hold to hold the seats and create a payment link."
        )
    else:
        phone = _ask_phone() if getattr(booking, "phone", None) is not None else ""
        _hold_and_pay(booking, show, block, phone)

    print(f"\n{BOLD}Show page:{RESET} {show.url}")
    print(
        f"{DIM}No card data is stored by this script; payment finishes on the "
        f"gateway in your browser.{RESET}"
    )
    _ask("\nPress enter to start over...")


def run_ui(adapter, booking, args, config: RankingConfig) -> int:
    while True:
        try:
            _flow(adapter, booking, args.movie, config, args.hold)
        except Back:
            continue


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cine.py",
        description="Browse Star Cineplex showtimes and pick the best seats.",
    )
    parser.add_argument("--movie", help="filter by title, e.g. 'hunger games'")
    parser.add_argument("--adapter", default="star")
    parser.add_argument("--cookies", help="path to an exported cookies.txt")
    parser.add_argument(
        "--hold",
        action="store_true",
        help="hold the seats and create a real payment link (needs cookies.txt)",
    )
    parser.add_argument(
        "--phone",
        help="mobile number for the booking (or set CINE_PHONE)",
    )
    parser.add_argument("--ideal", type=float, default=0.65, help="ideal row depth, 0=front 1=back")
    parser.add_argument("--min-row", type=float, default=0.0)
    parser.add_argument("--max-row", type=float, default=1.0)
    parser.add_argument("--wheelchair", action="store_true")
    args = parser.parse_args(argv)

    if args.cookies:
        os.environ["CINE_COOKIE_FILE"] = str(Path(args.cookies).expanduser())
    if args.phone:
        os.environ["CINE_PHONE"] = args.phone

    adapter, booking, _ = _wire(args.adapter)
    config = RankingConfig(
        ideal_row_ratio=args.ideal,
        min_row_ratio=args.min_row,
        max_row_ratio=args.max_row,
        allow_wheelchair=args.wheelchair,
    )

    try:
        return run_ui(adapter, booking, args, config)
    except Quit:
        print("\nbye")
        return 0
    except KeyboardInterrupt:
        print("\nbye")
        return 130
