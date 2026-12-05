# cineautomation

A small, opinionated **movie ticket bot** for Star Cineplex — built on top of
the `cine` seat-ranking engine in this repo. It defaults to *Avengers: Doomsday*
but works with any movie: change `DOOM_MOVIE_URL`.

It does one thing: when your target movie opens ticket sales, it automatically
finds the best seats, holds them, and pings you on Telegram with a payment link
you finish in the browser.

## What it does

1. **Watches** (unauthenticated) for shows of the target movie.
2. When a **2D** show appears with a lockable block → **signs in**, **holds** seats,
   creates the **SSLCommerz payment link**.
3. **Telegram**: sends the show, seats, total, hold expiry and payment URL.
4. You reply **`/ok`** → it stops re-locking and you pay in the browser.
5. If the hold is lost or the payment session expires → it releases, re-locks, and
   sends a fresh payment link.

It never touches card data, OTP, or 3-D Secure — you always finish payment yourself.

## Quick start

```bash
git clone https://github.com/MasadMoral/cineautomation.git
cd cineautomation
pip install -r requirements.txt
```

### 1. Telegram

1. Create a bot with [@BotFather](https://t.me/BotFather) on Telegram.
2. Send your bot `/start`.
3. Get your chat id from [@userinfobot](https://t.me/userinfobot).

### 2. Star Cineplex

- Put a valid Star session in `cookies.txt` (exported from your browser).
- Set a Bangladeshi mobile number in the booking config (e.g. `01712345678`).

### 3. Run setup

```bash
python3 doom.py --setup     # interactively writes .env (mode 600)
python3 doom.py --halls     # writes doom_halls.json catalog + lists venue/hall ids
python3 doom.py --tg-test   # verify Telegram works
```

### 4. Run the watcher

```bash
python3 doom.py            # DOOM_WATCH=1 + DOOM_ARM=1 -> polls and buys when ready
./doom_watch.py            # same thing (launcher that forces --watch)
```

## Commands

| Command | Meaning |
| --- | --- |
| `python3 doom.py --dry-run --once` | Show the best 2D block; buy nothing. |
| `python3 doom.py --yes --accept-terms --phone 01712345678` | Hold seats + get payment link. |
| `python3 doom.py --watch` | Always-on watcher (Telegram hold loop). |
| `python3 doom.py --halls` | Write/list all venue + hall ids. |
| `python3 doom.py --setup` | Interactive `.env` writer. |
| `python3 doom.py --tg-test` | Telegram connectivity test. |

### Telegram bot commands (while the watcher is armed)

| Command | Meaning |
| --- | --- |
| `/status` | Reply from the bot with live watcher state (movie, hold, seats, order). |
| `/released` | Reply from the bot telling you whether the target movie is released / a block is lockable. |
| `/force` | Run a fresh buy attempt right now (release current hold, rescan, hold, send payment link). |
| `/ok` | Stop re-locking; you finish payment in the browser. |

## How the watcher stays safe

- **Anonymous watching**: no cookies/token while polling; signs in only when a
  lockable block exists.
- **2D only**, price cap (`DOOM_MAX_SEAT_PRICE`), no recliners by default.
- **First day, first show**: the earliest showtime wins across every buy
  hall; venue priority only breaks exact start-time ties.
- **Lazy auth**: token dropped after a lost hold → back to anonymous polling.

## Hall fallbacks

The watcher is not locked to a single hall. Buy priority:

1. The primary hall (`DOOM_HALL_ID`) — listed first, so it wins any exact
   start-time tie.
2. Fallback venues/halls from `DOOM_HALL_FALLBACKS` (comma-separated, in
   priority order). Tokens are **venue numbers from `--halls`**
   (e.g. `3` = Bashundhara) or explicit hall ids/names.
   Example: `DOOM_HALL_FALLBACKS=4,3,9`.

Every hall of a fallback venue is scanned. Shows are ordered by
**earliest showtime first** across all buy halls, so a lower-priority venue's
show tonight comes before a higher-priority venue's show tomorrow. Venue/hall
priority only breaks exact start-time ties. Halls listed in
`DOOM_HALL_FALLBACK_INFO` are scanned for awareness but never auto-bought
(useful for other cities where you only want to *know*).

```bash
DOOM_HALL_FALLBACKS="4,3,9" python3 doom.py --dry-run --once
DOOM_HALL_FALLBACK_INFO="1,5" python3 doom.py --dry-run --once
```

`python3 doom.py --setup` now also asks for fallback halls / info-only halls.
Venue numbers match the `--halls` list exactly (venues sorted by name).

### Names come from the URL/API

Do not store movie, venue, or hall names in `.env`. The movie title is resolved
from `DOOM_MOVIE_URL` (slug) and the Star catalog; the venue/hall names come
from the catalog using `DOOM_VENUE_ID` / `DOOM_HALL_ID`. Changing the URL is
therefore enough to switch movies — no stale title can linger.

```dotenv
DOOM_MOVIE_URL=https://starcineplex.com/movies/resident-evil
DOOM_VENUE_ID=1ab63a71-af64-444f-85aa-d682bfd2609c
DOOM_HALL_ID=69ed9926-64d3-576c-b047-5bfc22b87803
```

## Notes

- Card/OTP/3-D Secure are intentionally never automated.
- Holds expire (~minutes); the bot extends and re-locks as needed.
- Secrets (`.env`, `cookies.txt`) are gitignored and never committed.

## Tests

```bash
python3 -m unittest discover -s tests -v
```
