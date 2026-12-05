#!/usr/bin/env python3
"""Print the private Phone Remote connection link.

The server deliberately never prints this link itself (it contains the
access token). Run this when you need it, e.g. to make a QR code:

    python3 show-url.py
    qrencode -t ansiutf8 "$(python3 show-url.py)"   # scan with phone

Keep the link private: anyone with it can drive this machine.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

TOKEN_FILE = Path(os.environ.get(
    "PHONE_REMOTE_TOKEN_FILE",
    Path.home() / ".config" / "phone-remote" / "token"))
PORT = int(os.environ.get("PHONE_REMOTE_PORT", "8765"))


def main():
    parser=argparse.ArgumentParser(description="Print the private Mage Hand connection link")
    parser.add_argument('--bluetooth',action='store_true',help='Use a private HTTPS endpoint for Bluefy')
    parser.add_argument('--https-base',default=os.environ.get('PHONE_REMOTE_HTTPS_URL'),help='Private HTTPS URL; also configurable with PHONE_REMOTE_HTTPS_URL')
    args=parser.parse_args()
    if args.bluetooth and not args.https_base:
        parser.error('Set PHONE_REMOTE_HTTPS_URL or pass --https-base with your private HTTPS URL.')
    if args.https_base:
        parsed=urlsplit(args.https_base)
        if parsed.scheme!='https' or not parsed.netloc or parsed.query or parsed.fragment or parsed.username:
            parser.error('HTTPS base must be an https:// URL without credentials, query, or fragment.')
    if not TOKEN_FILE.exists():
        print("No token file yet — start server.py once first.",
              file=sys.stderr)
        sys.exit(1)
    token = TOKEN_FILE.read_text().strip()
    if args.https_base:
        print(args.https_base.rstrip('/')+'/?token='+token)
        return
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
