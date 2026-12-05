#!/usr/bin/env python3
"""Print the private Phone Remote connection link.

The server deliberately never prints this link itself (it contains the
access token). Run this when you need it, e.g. to make a QR code:

    python3 show-url.py
    qrencode -t ansiutf8 "$(python3 show-url.py)"   # scan with phone

Keep the link private: anyone with it can drive this machine.
"""

import os
import subprocess
import sys
from pathlib import Path

TOKEN_FILE = Path(os.environ.get(
    "PHONE_REMOTE_TOKEN_FILE",
    Path.home() / ".config" / "phone-remote" / "token"))
PORT = int(os.environ.get("PHONE_REMOTE_PORT", "8765"))


def main():
    if not TOKEN_FILE.exists():
        print("No token file yet — start server.py once first.",
              file=sys.stderr)
        sys.exit(1)
    token = TOKEN_FILE.read_text().strip()
    try:
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True,
                             text=True, timeout=5)
        ip = out.stdout.split()[0]
    except Exception:  # noqa: BLE001 - fall through to error below
        print("Could not find a tailnet IP. Is Tailscale up?",
              file=sys.stderr)
        sys.exit(1)
    print(f"http://{ip}:{PORT}/?token={token}")


if __name__ == "__main__":
    main()
