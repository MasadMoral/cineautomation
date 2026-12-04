"""Best-effort desktop/phone notifications, with no hard dependency."""

from __future__ import annotations

import os
import shutil
import subprocess
import urllib.parse
import urllib.request


def notify(title: str, message: str) -> bool:
    """Try notify-send, then ntfy (via CINE_NTFY_TOPIC), then stdout."""
    if shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", title, message],
                check=True,
                timeout=5,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except (subprocess.SubprocessError, OSError):
            pass

    topic = os.environ.get("CINE_NTFY_TOPIC")
    if topic:
        try:
            url = f"https://ntfy.sh/{urllib.parse.quote(topic)}"
            req = urllib.request.Request(
                url,
                data=message.encode(),
                headers={"Title": title.encode("utf-8").decode("latin-1", "ignore")},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=10).read()
            return True
        except OSError:
            pass

    print(f"[notify] {title}: {message}", flush=True)
    return False
