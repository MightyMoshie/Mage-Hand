#!/usr/bin/env python3
"""Mage Hand input server with device hub and optional Bluetooth transport.

The input core preserves the tested touchpad, prediction, dragging, and lease
behavior. hub.py supplies the device registry and Litra routes.
"""

import argparse
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from collections import deque
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from hub import LitraLight, DeviceRegistry, make_hub_handler

HERE = Path(__file__).resolve().parent
HTML_FILE = HERE / "remote.html"
TOKEN_FILE = Path(os.environ.get("PHONE_REMOTE_TOKEN_FILE", Path.home() / ".config" / "phone-remote" / "token"))
DEFAULT_PORT = 8765


# ---------------------------------------------------------------- backends

class LogBackend:
    name = "log (dry run: nothing injected)"

    def move(self, dx, dy):
        print(f"[event] move dx={dx} dy={dy}", flush=True)

    def position(self, x, y):
        print(f"[event] position x={x} y={y}", flush=True)

    def scroll(self, dy):
        print(f"[event] scroll dy={dy}", flush=True)

    def click(self, button):
        print(f"[event] click {button}", flush=True)

    def left_button(self, down):
        print(f"[event] left button {'down' if down else 'up'}", flush=True)

    def key(self, key):
        print(f"[event] key {key}", flush=True)

    def type_text(self, text):
        print(f"[event] type {text!r}", flush=True)


class XdotoolBackend:
    name = "xdotool (X11)"

    _KEYMAP = {
        "enter": "Return", "backspace": "BackSpace", "tab": "Tab",
        "escape": "Escape", "left": "Left", "right": "Right",
        "up": "Up", "down": "Down",
    }
    _BUTTONS = {"left": "1", "right": "3", "middle": "2"}

    def _run(self, *args):
        subprocess.run(["xdotool", *args], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def move(self, dx, dy):
        self._run("mousemove_relative", "--", str(dx), str(dy))

    def position(self, x, y):
        screen = screen_geometry()
        self._run("mousemove", str(round(x * (screen["width"] - 1) / 65535)),
                  str(round(y * (screen["height"] - 1) / 65535)))

    def scroll(self, dy):
        # xdotool click 4 = scroll up, 5 = scroll down
        self._run("click", "4" if dy < 0 else "5")

    def click(self, button):
        self._run("click", self._BUTTONS.get(button, "1"))

    def left_button(self, down):
        self._run("mousedown" if down else "mouseup", "1")

    def key(self, key):
        self._run("key", self._KEYMAP.get(key, key))

    def type_text(self, text):
        self._run("type", "--", text)


class EvdevBackend:
    name = "evdev/uinput (X11 + Wayland)"

    _KEYMAP = {
        "enter": "KEY_ENTER", "backspace": "KEY_BACKSPACE", "tab": "KEY_TAB",
        "escape": "KEY_ESC", "left": "KEY_LEFT", "right": "KEY_RIGHT",
        "up": "KEY_UP", "down": "KEY_DOWN",
    }

    def __init__(self):
        import evdev
        from evdev import ecodes as e
        self._evdev = evdev
        self._e = e
        caps = {
            e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL],
            e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE]
                      + [getattr(e, f"KEY_{c}") for c in
                         "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"]
                      + [e.KEY_SPACE, e.KEY_ENTER, e.KEY_BACKSPACE,
                         e.KEY_TAB, e.KEY_ESC, e.KEY_LEFT, e.KEY_RIGHT,
                         e.KEY_UP, e.KEY_DOWN, e.KEY_LEFTSHIFT,
                         e.KEY_MINUS, e.KEY_EQUAL, e.KEY_LEFTBRACE,
                         e.KEY_RIGHTBRACE, e.KEY_BACKSLASH, e.KEY_SEMICOLON,
                         e.KEY_APOSTROPHE, e.KEY_COMMA, e.KEY_DOT,
                         e.KEY_SLASH, e.KEY_GRAVE],
        }
        self._mouse = evdev.UInput({e.EV_REL: caps[e.EV_REL],
                                   e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE]},
                                  name="Phone Remote Mouse")
        self._absolute = evdev.UInput({
            e.EV_ABS: [(e.ABS_X, evdev.AbsInfo(0, 0, 65535, 0, 0, 0)),
                       (e.ABS_Y, evdev.AbsInfo(0, 0, 65535, 0, 0, 0))],
            e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE],
        }, name="Phone Remote Screen Pointer", input_props=[e.INPUT_PROP_POINTER])
        self._ui = evdev.UInput({e.EV_KEY: [code for code in caps[e.EV_KEY]
                                          if code < e.BTN_MISC]},
                               name="Phone Remote Keyboard")
        self._scroll_remainder = 0
        self._shifted = {
            "!": "KEY_1", "@": "KEY_2", "#": "KEY_3", "$": "KEY_4",
            "%": "KEY_5", "^": "KEY_6", "&": "KEY_7", "*": "KEY_8",
            "(": "KEY_9", ")": "KEY_0", "_": "KEY_MINUS",
            "+": "KEY_EQUAL", "{": "KEY_LEFTBRACE", "}": "KEY_RIGHTBRACE",
            "|": "KEY_BACKSLASH", ":": "KEY_SEMICOLON",
            '"': "KEY_APOSTROPHE", "<": "KEY_COMMA", ">": "KEY_DOT",
            "?": "KEY_SLASH", "~": "KEY_GRAVE",
        }
        self._plain = {
            "-": "KEY_MINUS", "=": "KEY_EQUAL", "[": "KEY_LEFTBRACE",
            "]": "KEY_RIGHTBRACE", "\\": "KEY_BACKSLASH",
            ";": "KEY_SEMICOLON", "'": "KEY_APOSTROPHE",
            ",": "KEY_COMMA", ".": "KEY_DOT", "/": "KEY_SLASH",
            "`": "KEY_GRAVE", " ": "KEY_SPACE",
        }

    def _press(self, code):
        e = self._e
        self._ui.write(e.EV_KEY, code, 1)
        self._ui.write(e.EV_KEY, code, 0)
        self._ui.syn()

    def move(self, dx, dy):
        e = self._e
        self._mouse.write(e.EV_REL, e.REL_X, dx)
        self._mouse.write(e.EV_REL, e.REL_Y, dy)
        self._mouse.syn()

    def position(self, x, y):
        self._absolute.write(self._e.EV_ABS, self._e.ABS_X, x)
        self._absolute.write(self._e.EV_ABS, self._e.ABS_Y, y)
        self._absolute.syn()

    def scroll(self, dy):
        e = self._e
        # REL_WHEEL: positive = up; phone sends dy>0 for finger moving down
        self._scroll_remainder += dy
        steps = int(self._scroll_remainder / 24)
        if steps:
            self._scroll_remainder -= steps * 24
            self._mouse.write(e.EV_REL, e.REL_WHEEL, -steps)
            self._mouse.syn()

    def click(self, button):
        e = self._e
        code = {"left": e.BTN_LEFT, "right": e.BTN_RIGHT,
                "middle": e.BTN_MIDDLE}.get(button, e.BTN_LEFT)
        self._mouse.write(e.EV_KEY, code, 1)
        self._mouse.syn()
        # libinput debounces implausibly short mouse clicks. Give the press
        # its own input frame and a real duration before releasing it.
        try:
            time.sleep(0.04)
        finally:
            self._mouse.write(e.EV_KEY, code, 0)
            self._mouse.syn()

    def left_button(self, down):
        self._mouse.write(self._e.EV_KEY, self._e.BTN_LEFT, int(down))
        self._mouse.syn()

    def key(self, key):
        code = getattr(self._e, self._KEYMAP.get(key, ""), None)
        if code is not None:
            self._press(code)

    def type_text(self, text):
        e = self._e
        text = text.translate(str.maketrans({"’": "'", "‘": "'", "“": '"',
                                            "”": '"', "—": "-", "–": "-",
                                            "…": "...", "\u00a0": " "}))
        text = unicodedata.normalize("NFKD", text)
        for ch in text:
            if ch in "\n\r\t":
                self.key("tab" if ch == "\t" else "enter")
                continue
            if ch.isascii() and ch.isalpha():
                code = getattr(e, f"KEY_{ch.upper()}")
                shift = ch.isupper()
            elif ch.isascii() and ch.isdigit():
                code = getattr(e, f"KEY_{ch}")
                shift = False
            elif ch in self._shifted:
                code = getattr(e, self._shifted[ch])
                shift = True
            elif ch in self._plain:
                code = getattr(e, self._plain[ch])
                shift = False
            else:
                continue
            if shift:
                self._ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 1)
            self._press(code)
            if shift:
                self._ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 0)
                self._ui.syn()


def pick_backend(require_evdev=False):
    """Return the first backend that can actually run here."""
    try:
        backend = EvdevBackend()
        print("Input backend: evdev/uinput", flush=True)
        return backend
    except Exception as exc:  # noqa: BLE001 - fall through to next backend
        if require_evdev:
            raise RuntimeError(f"Real input required, evdev unavailable: {exc}") from exc
        print(f"evdev backend unavailable ({exc}); trying xdotool...",
              flush=True)
    if shutil.which("xdotool"):
        print("Input backend: xdotool", flush=True)
        return XdotoolBackend()
    print("No input backend available; using log-only dry run.", flush=True)
    print("  For real input: install python3-evdev and join the `input`",
          flush=True)
    print("  group (Wayland + X11), or install xdotool (X11 only).",
          flush=True)
    return LogBackend()


# ---------------------------------------------------------------- server

def load_or_create_token():
    if TOKEN_FILE.exists():
        os.chmod(TOKEN_FILE, 0o600)
        return TOKEN_FILE.read_text().strip()
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(24)
    TOKEN_FILE.write_text(token)
    os.chmod(TOKEN_FILE, stat.S_IRUSR | stat.S_IWUSR)
    return token


def tailnet_ip():
    try:
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True,
                             text=True, timeout=5)
        ips = out.stdout.split()
        if ips:
            return ips[0]
    except Exception:  # noqa: BLE001 - fall through to error below
        pass
    return None


class DragConflict(ValueError):
    pass


class DragState:
    """Lease a held button; release if the phone disappears or loses connection."""

    def __init__(self, backend, lock, timeout=3.0):
        self.backend, self.lock, self.timeout = backend, lock, timeout
        self.session = None
        self.retired = deque(maxlen=128)
        self.timer = None

    def _schedule(self, delay):
        self.timer = threading.Timer(delay, self._expire)
        self.timer.daemon = True
        self.timer.start()

    def _expire(self):
        with self.lock:
            if self.session is None:
                return
            remaining = self.deadline - time.monotonic()
            if remaining > 0:
                self._schedule(remaining)
            else:
                self._release()

    def _release(self):
        if self.session is None:
            return
        # Preserve the minimum click duration even for a quick button tap.
        time.sleep(max(0, 0.04 - (time.monotonic() - self.started)))
        self.backend.left_button(False)
        self.retired.append(self.session)
        self.session = None
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def handle(self, action, session):
        if self.session and time.monotonic() >= self.deadline:
            self._release()
        if action == "end":
            if self.session == session:
                self._release()
            elif session not in self.retired:
                # A page-close release can overtake an in-flight start.
                self.retired.append(session)
            return
        if session in self.retired or (self.session and self.session != session):
            raise DragConflict("Drag session is no longer available")
        if action == "start" and self.session is None:
            self.backend.left_button(True)
            self.session, self.started = session, time.monotonic()
            self.deadline = self.started + self.timeout
            self._schedule(self.timeout)
        elif self.session == session:
            self.deadline = time.monotonic() + self.timeout
        else:
            raise DragConflict("Drag session has ended")


def screen_geometry():
    try:
        result = subprocess.run(["kscreen-doctor", "-j"], capture_output=True,
                                text=True, timeout=3, check=True)
        size = json.loads(result.stdout)["screen"]["currentSize"]
        if 0 < int(size["width"]) <= 32768 and 0 < int(size["height"]) <= 32768:
            return {"width": int(size["width"]), "height": int(size["height"])}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    return {"width": 1920, "height": 1080}


def make_input_handler(backend, token, drag_timeout=3.0, screen=None, health_extra=None):
    input_lock = threading.Lock()
    drag = DragState(backend, input_lock, drag_timeout)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, *args):  # keep stdout for events only
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path in ("/", "/remote.html"):
                if HTML_FILE.exists():
                    self._send(200, HTML_FILE.read_bytes(), "text/html")
                else:
                    self._send(500, "remote.html missing next to server.py",
                               "text/plain")
            elif path == "/health":
                if not secrets.compare_digest(self.headers.get("X-Remote-Token", ""), token):
                    self._send(403, json.dumps({"ok": False, "error": "bad token"}))
                    return
                self._send(200, json.dumps(
                    {"ok": True, "backend": backend.name,
                     "screen": screen or {"width": 1920, "height": 1080}, **(health_extra or {})}))
            elif path == "/ble-transport.js":
                self._send(200, (HERE/"ble-transport.js").read_bytes(), "application/javascript")
            else:
                self._send(404, "not found", "text/plain")

        def do_POST(self):
            # One event per connection also prevents unread rejected bodies
            # from being parsed as a second HTTP request.
            self.close_connection = True
            if self.path not in ("/event", "/diagnostic"):
                self._send(404, "not found", "text/plain")
                return
            if not secrets.compare_digest(self.headers.get("X-Remote-Token", ""), token):
                self._send(403, json.dumps({"ok": False,
                                            "error": "bad token"}))
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 8192:
                    raise ValueError("invalid length")
                event = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/diagnostic":
                    if not isinstance(event, dict) or length > 1024:
                        raise ValueError("Invalid diagnostic")
                    safe = {field: str(event.get(field, "")).replace(token, "[redacted]")[:240]
                            for field in ("kind", "message")}
                    agent = self.headers.get("User-Agent", "")[:160]
                    print("Phone page diagnostic:", json.dumps(dict(safe, browser=agent)), flush=True)
                    self._send(204, b"")
                    return
                validate_event(event)
            except Exception:  # noqa: BLE001 - malformed input, not fatal
                self._send(400, json.dumps({"ok": False,
                                            "error": "bad json"}))
                return
            try:
                with input_lock:
                    self._inject(event)
            except DragConflict:
                self._send(409, json.dumps({"ok": False, "error": "drag session ended"}))
                return
            except Exception:
                self._send(500, json.dumps({"ok": False, "error": "input injection failed"}))
                return
            self._send(200, json.dumps({"ok": True}))

        def _inject(self, event):
            etype = event["type"]
            if etype == "move":
                backend.move(event["dx"], event["dy"])
            elif etype == "position":
                backend.position(event["x"], event["y"])
            elif etype == "scroll":
                backend.scroll(event["dy"])
            elif etype == "click":
                if drag.session is None:
                    backend.click(event["button"])
            elif etype == "drag":
                drag.handle(event["action"], event["id"])
            elif etype == "key":
                backend.key(event["key"])
            elif etype == "type":
                backend.type_text(event["text"])
            elif etype == "edit":
                for _ in range(event["remove"]):
                    backend.key("backspace")
                backend.type_text(event["text"])

    return Handler


def make_handler(backend, token, drag_timeout=3.0, screen=None, light=None, registry=None):
    light = light if light is not None else LitraLight()
    registry = registry if registry is not None else DeviceRegistry()
    base = make_input_handler(backend, token, drag_timeout, screen,
                              {"light_available": light.available})
    return make_hub_handler(base, token, light, registry)


def validate_event(event):
    if not isinstance(event, dict):
        raise ValueError("expected object")
    kind = event.get("type")
    if kind in ("move", "scroll"):
        for field in (("dx", "dy") if kind == "move" else ("dy",)):
            value = event.get(field)
            if type(value) is not int or abs(value) > 10000:
                raise ValueError("invalid delta")
    elif kind == "position":
        for field in ("x", "y"):
            if type(event.get(field)) is not int or not 0 <= event[field] <= 65535:
                raise ValueError("invalid position")
    elif kind == "key":
        if event.get("key") not in EvdevBackend._KEYMAP:
            raise ValueError("invalid key")
    elif kind == "click":
        if event.get("button") not in ("left", "middle", "right"):
            raise ValueError("invalid button")
    elif kind == "drag":
        if event.get("action") not in ("start", "keepalive", "end"):
            raise ValueError("invalid drag action")
        session = event.get("id")
        if not isinstance(session, str) or not 1 <= len(session) <= 64 or not session.isalnum():
            raise ValueError("invalid drag id")
    elif kind in ("type", "edit"):
        if not isinstance(event.get("text"), str) or len(event["text"]) > 1024:
            raise ValueError("invalid text")
        if kind == "edit" and (type(event.get("remove")) is not int or not 0 <= event["remove"] <= 1024):
            raise ValueError("invalid edit length")
    else:
        raise ValueError("unknown type")


def main():
    parser = argparse.ArgumentParser(
        description="Phone keyboard + touchpad server (Tailscale).")
    parser.add_argument("--host", default=None,
                        help="Bind address (default: tailnet IP)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Log input without injecting it")
    mode.add_argument("--require-evdev", action="store_true",
                        help="Fail instead of silently using a dry-run backend")
    args = parser.parse_args()

    host = args.host or tailnet_ip()
    if not host:
        print("Could not find a tailnet IP. Is Tailscale up? Or pass "
              "--host explicitly (e.g. --host 127.0.0.1 for local testing).",
              file=sys.stderr)
        sys.exit(1)

    backend = LogBackend() if args.dry_run else pick_backend(args.require_evdev)
    token = load_or_create_token()
    light = LitraLight()
    registry = DeviceRegistry()
    handler = make_handler(backend, token, screen=screen_geometry(), light=light, registry=registry)
    print("Litra light:", "configured" if light.available else "not configured", flush=True)
    server = ThreadingHTTPServer((host, args.port), handler)
    # The loopback listener shares the same input lock and drag state. It is
    # used by the BLE bridge and private HTTPS reverse proxy.
    if host != "127.0.0.1":
        local_server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
        threading.Thread(target=local_server.serve_forever, daemon=True).start()
    print(f"Phone remote listening on http://{host}:{args.port}/", flush=True)
    print("Phone link: run ./show-url.py (token kept out of service logs)", flush=True)
    print("Backend:", backend.name, flush=True)
    print("Press Ctrl-C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)


if __name__ == "__main__":
    main()
