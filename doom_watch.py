#!/usr/bin/env python3
"""Long-running Doomsday watcher (Telegram + keep-hold until /ok).

This is a thin launcher over ``doom.py --watch`` so the fast one-shot buyer and
the watcher share exactly the same selectors, ranking, and booking code.

    ./doom_watch.py
    ./doom_watch.py --dry-run --once
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

from doom import watch_main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(watch_main())
