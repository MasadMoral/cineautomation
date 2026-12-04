# cine

Seat picker for cinema sites: scrape a hall's seat map, then choose the **best block of N adjacent seats** — and if those are gone, the next best, and the next.

The ranking engine is the finished, tested part. Site scraping lives behind a tiny adapter interface, because every cinema site is different.

```
   A  WW. #.#..#.#.##.. ##.
   B  ... .#..##..#.... ###
   ...
   I  .## ..#.#OOO.#.#. ...
   ...
```

## Quickstart

Install the one dependency, then everything below runs offline against a synthetic hall:

```bash
pip install -r requirements.txt

# Try the ranker on a synthetic 14x21 hall
python3 -m cine demo -q 3

# More candidates + only the ids of the best block (for piping into a bot)
python3 -m cine demo -q 2 --ids          # -> I10,I11

# Rank a real seat map you already saved as JSON
python3 -m cine pick --file examples/sample_seats.json -q 2

# Poll for seats and notify (mock adapter)
python3 -m cine watch -q 3 --movie dune --hall imax --interval 60
```

`watch` prints a desktop notification via `notify-send`, or pushes to your phone if `CINE_NTFY_TOPIC` is set (ntfy.sh topic).

## Terminal UI

```bash
cd ~/Documents/cine
./cine.py                                   # browse every movie/branch
./cine.py --movie "hunger games"            # filter to one movie

# hold the seats and get a real SSLCommerz payment link
./cine.py --movie "hunger games" --hold --phone 01XXXXXXXXX
```

Numbered menus all the way down: **movie → branch → hall/showtime → quantity → seat preview**, with the top 5 seat blocks offered and the best one pre-selected. Blocks are always contiguous and never cross an aisle. With `--hold`, the last step asks for your phone + terms, holds the block, and prints (or opens) the payment URL.

Install it as a global command (the launcher fixes up `sys.path` and the cookie path, so a symlink works from anywhere):

```bash
ln -sf "$PWD/cine.py" ~/.local/bin/cine
cine --movie "hunger games"
```

### How far it actually gets

| Step | Status |
| --- | --- |
| List movies, branches, halls, showtimes | works (public API) |
| Live seat map | works (public API) |
| Best contiguous block, with fallbacks | works |
| Account login | works via imported cookies (token + refresh) |
| Hold seats | works (`inventory/api/shows/{id}/lock-seats`, 4 min, extendable) |
| Create the payment session | works (Next.js `startDirectPayment` action) |
| Card / OTP / 3-D Secure | human step on SSLCommerz |
| Ticket issued | after you pay on the gateway |

`--hold` really holds the seats and returns a **live SSLCommerz checkout URL**. Your account session is required for checkout, and the booking needs a phone number (`--phone`, `CINE_PHONE`, or the prompt). The script never sees card data; the last step happens in your browser.

The earlier `TOKEN_ORG_MISMATCH` was a wrong endpoint: holds live under the **inventory** gateway, not `ticketing`. Ticketing was only the checkout/payment service.

## How "best" is scored

Each candidate block gets a penalty, lowest wins:

| Signal | Effect |
| --- | --- |
| Distance from the ideal row (`--ideal`, default 0.65 = 65% back) | big |
| Horizontal distance from hall centre | big |
| Seats touching the side wall | small |
| Aisle access on either end | small bonus |
| Premium / recliner row | small bonus |

Hard rules: seats must be **contiguous**, a block never crosses an aisle, and wheelchairs are skipped unless `--wheelchair`. You get back a ranked list, so a failed hold just means trying `blocks[1]`.

Tuning flags: `-q/--quantity`, `--ideal`, `--min-row`, `--max-row`, `--top`, `--wheelchair`.

## Plugging in the real site

1. Open the site, go to a showtime, and open DevTools → Network → Fetch/XHR.
2. Click a showtime and watch for a request whose response contains seat rows, statuses, and prices. That JSON is all you need.
3. Implement the two methods in `cine/adapters/base.py`. `examples/adapter_skeleton.py` is a fill-in-the-blanks starting point:

```python
class MyCinema:
    def list_showtimes(self, movie=None, date=None) -> list[Showtime]: ...
    def seat_map(self, showtime) -> SeatMap: ...
```

4. Map their vocabulary onto ours: `status` → `available | taken | broken | blocked | wheelchair`, `kind` → `standard | premium | recliner`. Aisles are simply **missing columns** — don't invent seats for them.
5. Wire it into `cmd_watch()` in `cine/cli.py` and poll.

Heads-up: many sites render seats only in JavaScript, so a plain HTTP request may return an empty shell. If so, drive a real browser (Playwright with a persistent profile) and read the same JSON from the page, instead of fighting the frontend. Don't try to defeat CAPTCHAs or bot protection — this is built to help *you* buy tickets for yourself, not to bulk-buy.

## Star Cineplex (starcineplex.com) - live

Seat data is public, so this works with no login at all:

```bash
python3 -m cine watch --adapter star -q 2 \
  --movie "hunger games" --venue centrepoint --hall royal \
  --date 2026-12-04 --time 19:15 --once
```

```
The Hunger Games: Sunrise on the Reaping · Hall 2 (Royal) · Centrepoint, Uttara
  · Fri 04 Dec 19:15 · 2D · EN · ৳1,800 · 46 left
  · row D, seats 5-6 (good distance from screen, aisle access, premium)
```

The adapter uses these endpoints: `catalog/api/movies`, `catalog/api/venues`, `catalog/api/halls`, `inventory/api/shows`, and `inventory/api/shows/{id}/availability`. Aisles are real gaps in the column numbers, so a block never spans one.

## Using your Star Cineplex account

Password login is behind **Keycloak + Cloudflare Turnstile**, so an HTTP script can't sign in — and I'm not going to solve their CAPTCHA. The clean option is **cookie session reuse**: log in once in your browser, export the cookies, and the script trades them for an API token and refreshes it through the site's own `/api/auth/refresh`.

```bash
# 1. log in at https://starcineplex.com/login in your browser
# 2. export the starcineplex.com cookies as a Netscape cookies.txt
# 3. paste them into the file this repo already made for you
$EDITOR ~/Documents/cine/cookies.txt      # 0600, gitignored

# 4. verify the session
python3 -m cine auth
```

```
cookie file : /home/you/Documents/cine/cookies.txt
account     : you@example.com
api token   : valid until 2026-12-04 12:30:00 UTC
```

`./cookies.txt` in the repo is picked up automatically. You can also keep it elsewhere with `install -m 600 cookies.txt ~/.config/cine/star-cookies.txt`, or point `CINE_COOKIE_FILE` at it.

`--cookies PATH` works on `watch`/`buy` too, and `CINE_COOKIE_FILE` is respected.

| Option | Verdict |
| --- | --- |
| Cookie import + refresh | **Recommended.** No CAPTCHA, no stored password, revocable by logging out. |
| Password in env | Blocked: the password endpoints demand a Turnstile token. |
| Keycloak direct grant | Would route around a control they deliberately added. Not building it. |
| Storing the Bearer token | Expires in minutes; only the session cookie can refresh it. |

Cookies *are* the account: keep the file `0600`, never commit it, and logging out in the browser invalidates it.

Seat holds use `POST /inventory/api/shows/{id}/lock-seats` (4 minutes, extendable). Checkout is the site's own Next.js server action: it quotes the held order, then starts SSLCommerz and returns `checkoutUrl`. `buy --adapter star --yes --phone 01XXXXXXXXX` therefore reaches a real payment page, then stops at the bank's OTP/3-D Secure step.

### If Star ships a new build

The action ids (`cine/adapters/star.py` → `ACTION_QUOTE`, `ACTION_PAY`) are build hashes and will change. Symptoms: `unexpected response` or `404` from the checkout action. Re-capture them:

1. Open `https://starcineplex.com/shows/<showId>/seats` and log in.
2. DevTools → **Network** → **Fetch/XHR**, tick **Preserve log**, clear.
3. Pick seats, click **Continue**, stop on checkout (do not pay).
4. Find `POST https://starcineplex.com/checkout` with a **`Next-Action:`** header. There are two: the quote and the payment start.
5. Search the downloaded page JS for `createServerReference("…"` near `quoteDirectOrder` and `startDirectPayment`, or read the `Next-Action` header on each request. Put the new hashes in `ACTION_QUOTE` / `ACTION_PAY`.

For a bug report, export a HAR and redact it first:

```bash
python3 tools/sanitize_har.py ~/Downloads/capture.har -o capture.sanitized.har
```

It keeps URLs, methods, statuses, header **names**, and JSON shape, and replaces cookies, `Authorization`, JWTs, emails, card-length numbers, and token-ish fields with `<redacted>`.

> Never paste a live cookie or `Authorization` header into a chat. Cookies are the account; treat any pasted one as compromised and log out to revoke it.

## Doomsday fast buyer + always-on watcher

Star publishes a **show** only when showtimes exist, but the **movie** itself
(`avengers-doomsday`) is already in the catalog. So the Doomsday runner targets
the stable movie page + venue/hall and polls until a 2D show actually exists:

```bash
python3 doom.py --halls                       # writes doom_halls.json + prints every venue/hall id
python3 doom.py --setup                       # interactively write selectors + Telegram creds to .env
python3 doom.py --tg-test                    # check the Telegram credentials work

# dry run: best 2D block for the target, nothing is held
python3 doom.py --dry-run --once

# one-shot fast buy (arm: hold + payment link)
python3 doom.py --yes --accept-terms --phone 01XXXXXXXXX

# always-on watcher: anonymous polling + Telegram hold/re-lock until /ok
python3 doom.py --watch --interval 5
./doom_watch.py                                # launcher, same thing
```

### Doomsday selectors (all in `.env`)

| Key | Meaning | Default |
| --- | --- | --- |
| `DOOM_MOVIE_URL` | movie page, e.g. `https://starcineplex.com/movies/avengers-doomsday` | that page |
| `DOOM_MOVIE_SLUG` | stable slug used for discovery | `avengers-doomsday` |
| `DOOM_FORMAT` | screen format; strictly `2D` | `2D` |
| `DOOM_MAX_SEAT_PRICE` | max taka per seat; `0` = no cap | `800` |
| `DOOM_ALLOW_RECLINER` | keep watching recliner/semi-recliner seats | `0` |
| `DOOM_PIN_SHOW` | `1` to trust `DOOM_SHOW_ID`/`DOOM_SHOW_URL` instead of discovery | `0` |
| `DOOM_VENUE_ID` / `DOOM_HALL_ID` | exact venue/hall ids from `--halls` | unset |
| `DOOM_QUANTITY` | seats per block | `2` |
| `DOOM_WATCH` / `DOOM_TG_*` | watcher + Telegram hold loop | see below |
| `DOOM_ARM` / `DOOM_ACCEPT_TERMS` / `DOOM_PHONE` | arm the one-shot buy | off |

Behaviour while watching:

- **First day, first show** — matching shows are sorted by start time and the
  earliest 2D block wins, later fallbacks only if the hold fails.
- **No 3D** — the format filter drops anything that is not exactly `2D`.
- **No recliners by default** — ordinary seats only, then premium blocks.
- **Price cap** — shows whose cheapest seat is above `DOOM_MAX_SEAT_PRICE` are skipped.

## Buying (account + payment, no browser)

`buy` logs in, holds the best block, and starts payment over plain HTTP.

```bash
# Star Cineplex: cookies.txt + a booking phone
python3 -m cine buy --adapter star -q 2 --movie "hunger games" \
  --venue centrepoint --hall royal --date 2026-12-04 --time 19:15 \
  --phone 01XXXXXXXXX --yes

# Mock adapter (offline demo)
python3 -m cine buy -q 2 --movie dune --hall imax            # dry run: shows the seats
python3 -m cine buy -q 2 --movie dune --hall imax --yes      # hold them and pay
```

Three payment modes, plus one hard limit:

| Mode | What happens |
| --- | --- |
| `--pay handoff` (default) | Holds seats, prints the gateway URL, waits while you pay on your phone. |
| `--pay wallet` | Same thing — wallet PIN/OTP stays with you. |
| `--pay saved-card` | Charges a token the *site* issued (`CINE_CARD_TOKEN`). Star Cineplex refuses this: use handoff. |

**The limit:** 3-D Secure / OTP is a bank control. Nothing here bypasses it, and `PaymentMethod` rejects anything that looks like a card number before a request is even built. Star's hold lasts **4 minutes** and the script extends it once to about **6 minutes**, which is enough to open the gateway and pay; if you need longer, run it again. The realistic setup is: the script wins the race for seats, you tap the payment link inside the hold.

For a real site, add `cine/adapters/<name>.py` exposing:

```python
Adapter()   # CinemaAdapter: list_showtimes + seat_map, with a .http HttpSession
Booking()   # BookingFlow: reserve / pay / poll
LOGIN       # optional FormLogin for account automation
```

then `python3 -m cine buy --adapter <name> --yes`. `examples/booking_skeleton.py` is the template for the three booking calls.

## Waiting for the random release

Tickets go on sale at unpredictable times ~2 days out — that's exactly the case `watch` is for:

```bash
python3 -m cine watch -q 2 --movie "Dune" --hall "IMAX" --interval 45
```

It polls until a showtime appears with a block that fits, notifies once, and keeps watching for a better block. Swap `watch` for `buy --yes` when you want it to grab the seats the moment they appear; that loop retries on its own and moves to the next-best block if a hold fails.

## Doomsday watcher internals

`doom.py` / `doom_watch.py` share one hot path: `availability -> lock-seats -> extend-lock -> quote -> start payment`, then Telegram takes over.

- While watching, only **public** endpoints are hit (`/inventory/api/shows`, `/availability`) — no cookies, no `Authorization`, no account traffic.
- The first time a lockable block appears, the account token is exchanged and the hold runs (`FastBooking.ensure_auth()`); on a lost hold the token is dropped (`forget_auth()`) and polling returns to anonymous.
- Telegram sends the show, seats, total, hold expiry and payment URL; the user replies `/ok` to stop, or not at all and reminders + holds keep going.
- Hold expiry → extend; extend/hold loss → release + re-lock (fresh token); payment session expired → re-lock and send a fresh link.

## Layout

```
cine.py               launcher for the terminal UI
doom.py               Doomsday fast buyer + watcher (--setup, --halls, --watch)
doom_watch.py         always-on launcher for the Doomsday watcher
cookies.txt           paste your exported session here (gitignored, 0600)
doom_halls.json       local venue/hall catalog written by `doom.py --halls`
cine/models.py        Seat / Row / SeatMap + JSON parsing
cine/ranking.py       the scorer and fallback logic
cine/netsession.py    cookie jar, CSRF extraction, retries (no browser)
cine/auth.py          FormLogin, credentials, CookieAuth + refresh
cine/booking.py       Reservation / PaymentMethod / BookingFlow
cine/adapters/base.py Showtime + CinemaAdapter interface
cine/adapters/mock.py synthetic hall + fake gateway for demos
cine/adapters/star.py Star Cineplex: seats, holds, checkout action, poll
cine/tui.py           numbered-menu terminal UI
cine/cli.py           demo / pick / watch / buy / auth
tools/sanitize_har.py redact cookies/tokens from a HAR before sharing
tests/                ranking, booking, CSRF, Star, TUI, HAR (no network)
```

```bash
python3 -m unittest discover -s tests -v
```

## Legal

Scraping and automated purchasing are usually against a cinema's terms of service, and enforcement is typically account bans and cancelled orders. Use your own account, buy for yourself, don't resell, and don't hammer the site — `--interval` exists for a reason.

The payment guardrail is deliberate: raw card numbers are rejected, and OTP/3DS is left to the human. Don't work around that.
