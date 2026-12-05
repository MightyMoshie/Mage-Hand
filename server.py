#!/usr/bin/env python3
"""Phone-as-keyboard-and-touchpad server (v2).

Serves a phone UI page and injects mouse/keyboard events on this host.
Designed to run on the PC, reached from the phone over Tailscale.

Re-implemented Oct 30, 2026 from the Debian deployment changelog
(~/workspace/user/files/CHANGELOG.md). The exact deployed files live on
the Debian box at ~/Projects/Adam/work/phone-remote; this copy follows
the changelog's described behavior but is not byte-identical to them.

Security model (tailnet-private):
  - Binds to the tailnet IP by default (never 0.0.0.0 unless asked).
  - /event AND /health require the token (header X-Remote-Token),
    compared in constant time.
  - The private URL (with token) is never printed to stdout or logs;
    use show-url.py to display it.
  - Requests are size- and content-validated before any input is
    injected, and backend calls are serialized under one lock.

Input backends, tried in order:
  1. evdev/uinput (recommended; works on X11 and Wayland) with two
     virtual devices: "Phone Remote Mouse" and "Phone Remote Keyboard".
     Needs python3-evdev and write access to /dev/uinput.
  2. xdotool (X11 only).
  3. Log-only dry run, unless --require-evdev is given, in which case
     the server exits visibly instead of silently doing nothing.

Light control (Litra Beam tile):
  - POST /light (token-gated): {"action": "on"|"off", "brightness": 0-100,
    "temperature_k": 2700-6500, "temperature_percent": 0-100}. At least
    one field; temperature_k and temperature_percent are exclusive.
  - GET /light/status (token-gated): raw `litra-ctl -status` output.
  - Driven by the `litra-ctl` CLI (go-litra-beam), which talks to the
    light over USB or Bluetooth. Install it on this host and pair/connect
    the light to this host. Configure with LITRA_CTL (binary path,
    default "litra-ctl") and LITRA_DEVICE (light serial, optional).
  - If the binary is missing, the light endpoints report "light not
    configured" and the phone page hides the tile; the keyboard and
    touchpad keep working.

Mage Hand Hub (v1):
  - GET / serves hub.html: home page with a "This PC" tile
    (touchpad/keyboard at /remote.html), one tile per registered
    device, and an Add tile with a discovery sheet.
  - Devices live in devices.json next to server.py ({id, name, kind,
    address, driver}); loaded tolerantly, saved atomically.
  - GET /devices (list + available flags), POST /devices (add),
    DELETE /devices/<id> (remove), GET /devices/<id>/status,
    POST /devices/<id>/command, POST /devices/discover (litra-ctl
    -list plus an optional 5 s bleak BLE scan). All token-gated.
  - The PC/Mac running the server is the "node": it does the actual
    Bluetooth/WiFi talking; the phone is only the remote. A device
    with no driver yet gets an honest tile, never fake controls.

Usage:
    python3 server.py [--host HOST] [--port PORT] [--require-evdev]
    python3 show-url.py   # print the private connection link
"""

import argparse
import hmac
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
HTML_FILE = HERE / "remote.html"
TOKEN_FILE = Path(os.environ.get(
    "PHONE_REMOTE_TOKEN_FILE",
    Path.home() / ".config" / "phone-remote" / "token"))
DEFAULT_PORT = 8765

# Validation limits (checked before any injection happens).
MAX_MOVE = 5000          # |dx| / |dy| per move event
MAX_SCROLL = 500         # |dy| per scroll event
MAX_TEXT = 1000          # chars per type event
MAX_BODY = 65536         # request body bytes

# Litra Beam control (go-litra-beam litra-ctl). Override with env vars.
LITRA_CTL = os.environ.get("LITRA_CTL", "litra-ctl")
LITRA_DEVICE = os.environ.get("LITRA_DEVICE", "")  # light serial, optional
LITRA_MIN_TEMP_K = 2700
LITRA_MAX_TEMP_K = 6500

# Mage Hand Hub: home page + device registry.
HUB_FILE = HERE / "hub.html"
DEVICES_FILE = Path(os.environ.get("PHONE_REMOTE_DEVICES_FILE",
                                  HERE / "devices.json"))
MAX_DEVICES = 50
MAX_NAME_LEN = 60
MAX_ADDRESS_LEN = 64
ALLOWED_DEVICE_KINDS = {"litra", "ble"}
ALLOWED_KEYS = {"enter", "backspace", "tab", "escape",
                "left", "right", "up", "down"}
ALLOWED_BUTTONS = {"left", "right", "middle"}


# ---------------------------------------------------------------- backends

class LogBackend:
    name = "log (dry run: nothing injected)"

    def move(self, dx, dy):
        print(f"[event] move dx={dx} dy={dy}", flush=True)

    def scroll(self, dy):
        print(f"[event] scroll dy={dy}", flush=True)

    def click(self, button):
        print(f"[event] click {button}", flush=True)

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

    def scroll(self, dy):
        self._run("click", "4" if dy < 0 else "5")

    def click(self, button):
        self._run("click", self._BUTTONS.get(button, "1"))

    def key(self, key):
        self._run("key", self._KEYMAP.get(key, key))

    def type_text(self, text):
        self._run("type", "--", text)


class EvdevBackend:
    """Two virtual devices: mouse (relative + buttons) and keyboard.

    Click fix from the changelog: the first version sent button down and
    up in a single frame and Wayland receivers dropped the clicks. Clicks
    now hold 40 ms between press and release, with the release in a
    finally block so a failure can't leave a button stuck down.
    """
    name = "evdev/uinput (X11 + Wayland)"

    _KEYMAP = {
        "enter": "KEY_ENTER", "backspace": "KEY_BACKSPACE", "tab": "KEY_TAB",
        "escape": "KEY_ESC", "left": "KEY_LEFT", "right": "KEY_RIGHT",
        "up": "KEY_UP", "down": "KEY_DOWN",
    }
    CLICK_HOLD_SECS = 0.04

    def __init__(self):
        import evdev
        from evdev import ecodes as e
        self._evdev = evdev
        self._e = e
        self._mouse = evdev.UInput(
            {e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL],
             e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE]},
            name="Phone Remote Mouse")
        key_codes = ([getattr(e, f"KEY_{c}") for c in
                      "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"]
                     + [e.KEY_SPACE, e.KEY_ENTER, e.KEY_BACKSPACE,
                        e.KEY_TAB, e.KEY_ESC, e.KEY_LEFT, e.KEY_RIGHT,
                        e.KEY_UP, e.KEY_DOWN, e.KEY_LEFTSHIFT,
                        e.KEY_MINUS, e.KEY_EQUAL, e.KEY_LEFTBRACE,
                        e.KEY_RIGHTBRACE, e.KEY_BACKSLASH, e.KEY_SEMICOLON,
                        e.KEY_APOSTROPHE, e.KEY_COMMA, e.KEY_DOT,
                        e.KEY_SLASH, e.KEY_GRAVE])
        self._kbd = evdev.UInput({e.EV_KEY: key_codes},
                                 name="Phone Remote Keyboard")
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

    def _press_key(self, code):
        e = self._e
        self._kbd.write(e.EV_KEY, code, 1)
        self._kbd.write(e.EV_KEY, code, 0)
        self._kbd.syn()

    def move(self, dx, dy):
        e = self._e
        self._mouse.write(e.EV_REL, e.REL_X, dx)
        self._mouse.write(e.EV_REL, e.REL_Y, dy)
        self._mouse.syn()

    def scroll(self, dy):
        e = self._e
        # REL_WHEEL: positive = up; phone sends dy>0 for finger moving down.
        steps = -1 if dy > 0 else 1
        self._mouse.write(e.EV_REL, e.REL_WHEEL, steps)
        self._mouse.syn()

    def click(self, button):
        e = self._e
        code = {"left": e.BTN_LEFT, "right": e.BTN_RIGHT,
                "middle": e.BTN_MIDDLE}.get(button, e.BTN_LEFT)
        try:
            self._mouse.write(e.EV_KEY, code, 1)
            self._mouse.syn()
            time.sleep(self.CLICK_HOLD_SECS)
        finally:
            self._mouse.write(e.EV_KEY, code, 0)
            self._mouse.syn()

    def key(self, key):
        code = getattr(self._e, self._KEYMAP.get(key, ""), None)
        if code is not None:
            self._press_key(code)

    def type_text(self, text):
        # Only supported ASCII is translated; anything else is skipped.
        e = self._e
        for ch in text:
            if ch.isalpha() and ch.isascii():
                code = getattr(e, f"KEY_{ch.upper()}")
                shift = ch.isupper()
            elif ch.isdigit():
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
                self._kbd.write(e.EV_KEY, e.KEY_LEFTSHIFT, 1)
            self._press_key(code)
            if shift:
                self._kbd.write(e.EV_KEY, e.KEY_LEFTSHIFT, 0)
                self._kbd.syn()


class LitraLight:
    """Litra Beam control via the litra-ctl CLI (go-litra-beam).

    litra-ctl talks to the light over USB or Bluetooth; it must be
    installed on this host and the light paired/connected to this host.
    Calls use an argv list (never a shell) with a timeout, and a failed
    call surfaces litra-ctl's own error (truncated) so a flag or
    pairing problem is visible instead of silent.
    """

    name = "litra-ctl"

    def __init__(self, ctl=LITRA_CTL, device=LITRA_DEVICE):
        self._ctl = ctl
        self._device = device
        self._available = shutil.which(ctl) is not None

    @property
    def available(self):
        return self._available

    def _run(self, *args, timeout=10):
        if not self._available:
            raise RuntimeError(
                "light not configured: litra-ctl not found "
                "(install go-litra-beam; set LITRA_CTL if it is not on PATH)")
        cmd = [self._ctl]
        if self._device:
            cmd += ["-device", self._device]
        cmd += [str(a) for a in args]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True,
                                 timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError("litra-ctl timed out")
        if out.returncode != 0:
            detail = (out.stderr or out.stdout or "litra-ctl failed").strip()
            raise RuntimeError(detail[:200])
        return out.stdout.strip()

    def status(self):
        return self._run("-status")

    def list_serials(self):
        """Serials of Litra lights visible to this host (one per line)."""
        out = self._run("-list")
        return [line.strip() for line in out.splitlines() if line.strip()]

    def apply(self, action=None, brightness=None, temperature_k=None,
              temperature_percent=None):
        args = []
        if action == "on":
            args.append("-on")
        elif action == "off":
            args.append("-off")
        if brightness is not None:
            args += ["-brightness", brightness]
        if temperature_k is not None:
            args += ["-temperature", temperature_k]
        if temperature_percent is not None:
            args += ["-temperature-percent", temperature_percent]
        self._run(*args)
        # Read back the real state so the phone shows what the light did.
        try:
            return self.status()
        except RuntimeError:
            return ""


def pick_backend(require_evdev=False):
    """Return the first backend that can actually run here."""
    try:
        backend = EvdevBackend()
        print("Input backend: evdev/uinput", flush=True)
        return backend
    except Exception as exc:  # noqa: BLE001 - fall through to next backend
        print(f"evdev backend unavailable ({exc})", flush=True)
        if require_evdev:
            print("ERROR: --require-evdev given; refusing dry-run mode.",
                  file=sys.stderr)
            sys.exit(1)
        print("Trying xdotool...", flush=True)
    if shutil.which("xdotool"):
        print("Input backend: xdotool", flush=True)
        return XdotoolBackend()
    print("No input backend available; using log-only dry run.", flush=True)
    print("  For real input: install python3-evdev (Wayland + X11), or",
          flush=True)
    print("  install xdotool (X11 only).", flush=True)
    return LogBackend()


# ---------------------------------------------------------------- server

def load_or_create_token():
    if TOKEN_FILE.exists():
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


def _valid_int(value, limit):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = int(value)
    return value if abs(value) <= limit else None


def _valid_range(value, low, high):
    """Return the int value if low <= value <= high, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = int(value)
    return value if low <= value <= high else None


def validate_event(event):
    """Return (ok, error). Nothing reaches the backend unless ok."""
    if not isinstance(event, dict):
        return False, "event must be an object"
    etype = event.get("type")
    if etype == "move":
        dx = _valid_int(event.get("dx"), MAX_MOVE)
        dy = _valid_int(event.get("dy"), MAX_MOVE)
        if dx is None or dy is None:
            return False, "bad move delta"
    elif etype == "scroll":
        if _valid_int(event.get("dy"), MAX_SCROLL) is None:
            return False, "bad scroll delta"
    elif etype == "click":
        if event.get("button") not in ALLOWED_BUTTONS:
            return False, "bad button"
    elif etype == "key":
        if event.get("key") not in ALLOWED_KEYS:
            return False, "bad key"
    elif etype == "type":
        text = event.get("text")
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            return False, "bad text"
    else:
        return False, "unknown type"
    return True, ""


def validate_light(command):
    """Return (ok, error). Mirrors validate_event for /light bodies."""
    if not isinstance(command, dict):
        return False, "command must be an object"
    action = command.get("action")
    if action is not None and action not in ("on", "off"):
        return False, "bad action"
    brightness = command.get("brightness")
    if brightness is not None and _valid_range(brightness, 0, 100) is None:
        return False, "bad brightness"
    temp_k = command.get("temperature_k")
    if temp_k is not None and _valid_range(
            temp_k, LITRA_MIN_TEMP_K, LITRA_MAX_TEMP_K) is None:
        return False, "bad temperature_k"
    temp_pct = command.get("temperature_percent")
    if temp_pct is not None and _valid_range(temp_pct, 0, 100) is None:
        return False, "bad temperature_percent"
    if temp_k is not None and temp_pct is not None:
        return False, "pick one temperature"
    if (action is None and brightness is None
            and temp_k is None and temp_pct is None):
        return False, "nothing to do"
    return True, ""


def _light_kwargs(body):
    """Validated /light body -> LitraLight.apply() kwargs."""
    return {
        "action": body.get("action"),
        "brightness": _valid_range(body.get("brightness"), 0, 100)
        if body.get("brightness") is not None else None,
        "temperature_k": _valid_range(body.get("temperature_k"),
                                      LITRA_MIN_TEMP_K, LITRA_MAX_TEMP_K)
        if body.get("temperature_k") is not None else None,
        "temperature_percent": _valid_range(body.get("temperature_percent"),
                                            0, 100)
        if body.get("temperature_percent") is not None else None,
    }


# ---------------------------------------------------------------- hub

class DeviceRegistry:
    """devices.json registry: entries {id, name, kind, address, driver}.

    Loads tolerantly: a missing or corrupt file (or a non-list) starts
    empty and logs a warning — the server never crashes over it.
    Saves atomically (temp file + os.replace) under its own lock.
    """

    def __init__(self, path=DEVICES_FILE):
        self._path = path
        self._lock = threading.Lock()
        self._devices = self._load()

    def _load(self):
        try:
            data = json.loads(self._path.read_text())
        except FileNotFoundError:
            return []
        except Exception as exc:  # noqa: BLE001 - corrupt file, start empty
            print(f"devices.json unreadable ({exc}); starting empty",
                  flush=True)
            return []
        if not isinstance(data, list):
            print("devices.json is not a list; starting empty", flush=True)
            return []
        out = []
        for entry in data:
            if (isinstance(entry, dict)
                    and isinstance(entry.get("id"), str)
                    and isinstance(entry.get("kind"), str)
                    and isinstance(entry.get("name"), str)):
                out.append({
                    "id": entry["id"],
                    "name": entry["name"],
                    "kind": entry["kind"],
                    "address": entry.get("address") or "",
                    "driver": entry.get("driver") or entry["kind"],
                })
        return out

    def list(self):
        with self._lock:
            return [dict(d) for d in self._devices]

    def get(self, device_id):
        with self._lock:
            for d in self._devices:
                if d["id"] == device_id:
                    return dict(d)
        return None

    def add(self, name, kind, address):
        with self._lock:
            device = {
                "id": secrets.token_hex(4),
                "name": name,
                "kind": kind,
                "address": address,
                "driver": kind,
            }
            self._devices.append(device)
            self._save_locked()
            return dict(device)

    def remove(self, device_id):
        with self._lock:
            before = len(self._devices)
            self._devices = [d for d in self._devices
                             if d["id"] != device_id]
            if len(self._devices) == before:
                return False
            self._save_locked()
            return True

    def _save_locked(self):
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._devices, indent=2))
        os.replace(tmp, self._path)


def _device_view(device, light):
    """Registry entry plus a live `available` flag (no slow calls)."""
    if device["kind"] == "litra":
        available = light.available
    else:
        available = False  # no driver yet
    return {**device, "available": available}


def validate_device(body):
    """Return (ok, error) for a POST /devices body."""
    if not isinstance(body, dict):
        return False, "device must be an object"
    kind = body.get("kind")
    if kind not in ALLOWED_DEVICE_KINDS:
        return False, "bad kind"
    name = body.get("name")
    if (not isinstance(name, str) or not name.strip()
            or len(name) > MAX_NAME_LEN):
        return False, "bad name"
    address = body.get("address") or ""
    if not isinstance(address, str) or len(address) > MAX_ADDRESS_LEN:
        return False, "bad address"
    # An address is an identifier (serial/MAC), never a command: only
    # letters, digits and : - _ . are allowed.
    if address and not all(c.isalnum() or c in ":._-" for c in address):
        return False, "bad address"
    return True, ""


async def _ble_scan(bleak, timeout=5):
    return await bleak.BleakScanner.discover(timeout=timeout)


def discover_devices(light):
    """Best-effort scan of what the node can see. Never raises: each
    scanner reports in `scanned` and a failing one just contributes
    nothing. The caller (an explicit Scan tap) pays the scan time;
    other requests keep working on their own threads."""
    found = []
    scanned = {}
    # Litra: litra-ctl -list (USB or Bluetooth, whichever the node has).
    if light.available:
        try:
            serials = light.list_serials()
            scanned["litra"] = True
            for serial in serials:
                found.append({"kind": "litra", "name": "Litra Beam",
                              "address": serial})
        except RuntimeError as exc:
            scanned["litra"] = False
            scanned["litra_error"] = str(exc)[:200]
    else:
        scanned["litra"] = False
        scanned["litra_note"] = "litra-ctl not installed on this node"
    # BLE: optional bleak, short scan. Guarded import — the server is
    # stdlib-only without it.
    try:
        import bleak
    except ImportError:
        scanned["ble"] = False
        scanned["ble_note"] = "BLE scanning needs the bleak package"
    else:
        try:
            import asyncio
            devices = asyncio.run(_ble_scan(bleak, timeout=5))
            scanned["ble"] = True
            for d in devices:
                found.append({"kind": "ble",
                              "name": d.name or "Unknown device",
                              "address": d.address})
        except Exception as exc:  # noqa: BLE001 - report, don't crash
            scanned["ble"] = False
            scanned["ble_error"] = str(exc)[:200]
    return {"devices": found, "scanned": scanned}


def make_handler(backend, token, lock, light, registry):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            super().setup()
            self.request.settimeout(30)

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
            if ctype == "text/html":
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; style-src 'unsafe-inline'; "
                    "script-src 'unsafe-inline'; connect-src 'self'")
            self.end_headers()
            self.wfile.write(data)

        def _authed(self):
            given = self.headers.get("X-Remote-Token") or ""
            return hmac.compare_digest(
                given, token) and len(given) == len(token)

        def do_GET(self):
            # Route on the path only: the private link carries ?token=...
            path = urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            if path == "/":
                if HUB_FILE.exists():
                    self._send(200, HUB_FILE.read_bytes(), "text/html")
                else:
                    self._send(500, "hub.html missing next to server.py",
                               "text/plain")
            elif path == "/remote.html":
                if HTML_FILE.exists():
                    self._send(200, HTML_FILE.read_bytes(), "text/html")
                else:
                    self._send(500, "remote.html missing next to server.py",
                               "text/plain")
            elif path == "/health":
                if not self._authed():
                    self._send(403, json.dumps({"ok": False,
                                                "error": "bad token"}))
                    return
                self._send(200, json.dumps(
                    {"ok": True, "backend": backend.name,
                     "light_available": light.available}))
            elif path == "/light/status":
                if not self._authed():
                    self._send(403, json.dumps({"ok": False,
                                                "error": "bad token"}))
                    return
                if not light.available:
                    self._send(503, json.dumps(
                        {"ok": False, "available": False,
                         "error": "light not configured"}))
                    return
                try:
                    status = light.status()
                except RuntimeError as exc:
                    self._send(502, json.dumps(
                        {"ok": False, "available": True,
                         "error": str(exc)}))
                    return
                self._send(200, json.dumps(
                    {"ok": True, "available": True, "status": status}))
            elif path == "/devices":
                if not self._authed():
                    self._send(403, json.dumps({"ok": False,
                                                "error": "bad token"}))
                    return
                # In-memory read only: never blocks on a driver.
                self._send(200, json.dumps(
                    {"ok": True, "devices": [
                        _device_view(d, light) for d in registry.list()]}))
            elif (len(parts) == 3 and parts[0] == "devices"
                    and parts[2] == "status"):
                if not self._authed():
                    self._send(403, json.dumps({"ok": False,
                                                "error": "bad token"}))
                    return
                device = registry.get(parts[1])
                if device is None:
                    self._send(404, json.dumps(
                        {"ok": False, "error": "unknown device"}))
                    return
                if device["kind"] != "litra":
                    self._send(200, json.dumps(
                        {"ok": False, "error": "no driver yet"}))
                    return
                dev_light = LitraLight(device=device["address"])
                if not dev_light.available:
                    self._send(503, json.dumps(
                        {"ok": False, "available": False,
                         "error": "light not configured"}))
                    return
                try:
                    status = dev_light.status()
                except RuntimeError as exc:
                    self._send(502, json.dumps(
                        {"ok": False, "available": True,
                         "error": str(exc)}))
                    return
                self._send(200, json.dumps(
                    {"ok": True, "available": True, "status": status}))
            else:
                self._send(404, "not found", "text/plain")

        def do_POST(self):
            path = urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            if path not in ("/event", "/light") and not (
                    parts and parts[0] == "devices"):
                self._send(404, "not found", "text/plain")
                return
            if not self._authed():
                self._send(403, json.dumps({"ok": False,
                                            "error": "bad token"}))
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                self._send(400, json.dumps({"ok": False,
                                            "error": "bad length"}))
                return
            if length > MAX_BODY:
                self._send(413, json.dumps({"ok": False,
                                            "error": "body too large"}))
                return
            try:
                event = json.loads(self.rfile.read(length) or b"{}")
            except Exception:  # noqa: BLE001 - malformed input, not fatal
                self._send(400, json.dumps({"ok": False,
                                            "error": "bad json"}))
                return
            if parts and parts[0] == "devices":
                self._handle_devices_post(parts, event)
                return
            if path == "/light":
                ok, error = validate_light(event)
                if not ok:
                    self._send(400, json.dumps({"ok": False, "error": error}))
                    return
                if not light.available:
                    self._send(503, json.dumps(
                        {"ok": False, "error": "light not configured"}))
                    return
                try:
                    # Same lock as input events: one device call at a time.
                    with lock:
                        status = light.apply(**_light_kwargs(event))
                except RuntimeError as exc:
                    self._send(502, json.dumps({"ok": False,
                                                "error": str(exc)}))
                    return
                self._send(200, json.dumps({"ok": True, "status": status}))
                return
            ok, error = validate_event(event)
            if not ok:
                self._send(400, json.dumps({"ok": False, "error": error}))
                return
            try:
                # Serialize so concurrent requests can't interleave
                # modifiers with keys, or button state with movement.
                with lock:
                    etype = event["type"]
                    if etype == "move":
                        backend.move(int(event["dx"]), int(event["dy"]))
                    elif etype == "scroll":
                        backend.scroll(int(event["dy"]))
                    elif etype == "click":
                        backend.click(event["button"])
                    elif etype == "key":
                        backend.key(event["key"])
                    elif etype == "type":
                        backend.type_text(str(event["text"]))
            except Exception as exc:  # noqa: BLE001 - report, don't crash
                self._send(500, json.dumps({"ok": False,
                                            "error": str(exc)}))
                return
            self._send(200, json.dumps({"ok": True}))

        def _handle_devices_post(self, parts, body):
            if parts == ["devices", "discover"]:
                result = discover_devices(light)
                self._send(200, json.dumps({"ok": True, **result}))
                return
            if parts == ["devices"]:
                ok, error = validate_device(body)
                if not ok:
                    self._send(400, json.dumps({"ok": False, "error": error}))
                    return
                if len(registry.list()) >= MAX_DEVICES:
                    self._send(400, json.dumps(
                        {"ok": False, "error": "too many devices"}))
                    return
                kind = body["kind"]
                address = body.get("address") or ""
                if kind == "litra" and address and light.available:
                    # Verify the serial is actually visible to this node.
                    try:
                        serials = light.list_serials()
                    except RuntimeError as exc:
                        self._send(502, json.dumps(
                            {"ok": False, "error": str(exc)}))
                        return
                    if address not in serials:
                        self._send(400, json.dumps(
                            {"ok": False, "error":
                             f"no Litra with serial {address} on this node"}))
                        return
                # litra-ctl missing: still allow the add; the tile shows
                # the device as unavailable until the tool is installed.
                try:
                    device = registry.add(body["name"].strip(), kind, address)
                except OSError as exc:
                    self._send(500, json.dumps(
                        {"ok": False,
                         "error": f"could not save devices: {exc}"}))
                    return
                self._send(201, json.dumps(
                    {"ok": True, "device": _device_view(device, light)}))
                return
            if (len(parts) == 3 and parts[0] == "devices"
                    and parts[2] == "command"):
                device = registry.get(parts[1])
                if device is None:
                    self._send(404, json.dumps(
                        {"ok": False, "error": "unknown device"}))
                    return
                if device["kind"] != "litra":
                    self._send(400, json.dumps(
                        {"ok": False, "error": "no driver yet"}))
                    return
                ok, error = validate_light(body)
                if not ok:
                    self._send(400, json.dumps({"ok": False, "error": error}))
                    return
                # Same shared driver as /light, targeted at this device.
                dev_light = LitraLight(device=device["address"])
                if not dev_light.available:
                    self._send(503, json.dumps(
                        {"ok": False, "error": "light not configured"}))
                    return
                try:
                    with lock:
                        status = dev_light.apply(**_light_kwargs(body))
                except RuntimeError as exc:
                    self._send(502, json.dumps({"ok": False,
                                                "error": str(exc)}))
                    return
                self._send(200, json.dumps({"ok": True, "status": status}))
                return
            self._send(404, "not found", "text/plain")

        def do_DELETE(self):
            path = urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            if len(parts) == 2 and parts[0] == "devices":
                if not self._authed():
                    self._send(403, json.dumps({"ok": False,
                                                "error": "bad token"}))
                    return
                try:
                    removed = registry.remove(parts[1])
                except OSError as exc:
                    self._send(500, json.dumps(
                        {"ok": False,
                         "error": f"could not save devices: {exc}"}))
                    return
                if not removed:
                    self._send(404, json.dumps(
                        {"ok": False, "error": "unknown device"}))
                    return
                self._send(200, json.dumps({"ok": True}))
                return
            self._send(404, "not found", "text/plain")

    return Handler


def main():
    parser = argparse.ArgumentParser(
        description="Phone keyboard + touchpad server (Tailscale).")
    parser.add_argument("--host", default=None,
                        help="Bind address (default: tailnet IP)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--require-evdev", action="store_true",
                        help="Exit instead of falling back to dry-run mode")
    args = parser.parse_args()

    host = args.host or tailnet_ip()
    if not host:
        print("Could not find a tailnet IP. Is Tailscale up? Or pass "
              "--host explicitly (e.g. --host 127.0.0.1 for local testing).",
              file=sys.stderr)
        sys.exit(1)

    backend = pick_backend(require_evdev=args.require_evdev)
    token = load_or_create_token()
    light = LitraLight()
    print("Litra light:", "available (litra-ctl found)" if light.available
          else "not configured (litra-ctl not found)", flush=True)
    registry = DeviceRegistry()
    print(f"Devices: {len(registry.list())} registered", flush=True)
    lock = threading.Lock()
    server = ThreadingHTTPServer((host, args.port),
                                 make_handler(backend, token, lock, light,
                                              registry))
    server.daemon_threads = True
    print(f"Phone remote listening on http://{host}:{args.port}/", flush=True)
    print("Backend:", backend.name, flush=True)
    print("Private link (with token): run  python3 show-url.py", flush=True)
    print("Press Ctrl-C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)


if __name__ == "__main__":
    main()
