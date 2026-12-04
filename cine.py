#!/usr/bin/env python3
"""Launcher for the interactive cinema UI.

    ./cine.py
    ./cine.py --movie "hunger games"
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

# Keep the repo-local cookie jar working even when this file is symlinked.
cookie_file = REPO / "cookies.txt"
if cookie_file.exists() and not os.environ.get("CINE_COOKIE_FILE"):
    os.environ["CINE_COOKIE_FILE"] = str(cookie_file)

from cine.tui import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
