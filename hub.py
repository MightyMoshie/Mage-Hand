"""Mage Hand device hub and Litra driver, independent of input injection."""
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
from pathlib import Path
from urllib.parse import urlparse

HERE=Path(__file__).resolve().parent
HUB_FILE=HERE/'hub.html'
HTML_FILE=HERE/'remote.html'
LITRA_CTL=os.environ.get('LITRA_CTL','litra-ctl')
LITRA_DEVICE=os.environ.get('LITRA_DEVICE','')
LITRA_MIN_TEMP_K=2700
LITRA_MAX_TEMP_K=6500
DEVICES_FILE=Path(os.environ.get('PHONE_REMOTE_DEVICES_FILE',Path.home()/'.config/phone-remote/devices.json'))
MAX_DEVICES=50
MAX_NAME_LEN=60
MAX_ADDRESS_LEN=64
MAX_BODY=65536
ALLOWED_DEVICE_KINDS={'litra','ble'}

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
        """Extract serials from litra-ctl's labeled rows or older bare rows."""
        out = self._run("-list")
        serials = []
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("Serial Number:"):
                serial = line.removeprefix("Serial Number:").partition(", Path:")[0].strip()
            else:
                serial = line
            if re.fullmatch(r"[A-Za-z0-9:._-]{1,64}", serial) and serial not in serials:
                serials.append(serial)
        return serials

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

def _valid_range(value, low, high):
    """Return the int value if low <= value <= high, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = int(value)
    return value if low <= value <= high else None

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
        source = self._path
        legacy = HERE / "devices.json"
        if (source == DEVICES_FILE and not os.environ.get("PHONE_REMOTE_DEVICES_FILE")
                and not source.exists() and legacy.exists()):
            # Read the old registry without deleting it; the next successful
            # mutation writes the new per-user configuration file.
            source = legacy
        try:
            data = json.loads(source.read_text())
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
            try:
                self._save_locked()
            except OSError:
                self._devices.pop()
                raise
            return dict(device)

    def remove(self, device_id):
        with self._lock:
            previous = self._devices
            before = len(self._devices)
            self._devices = [d for d in self._devices
                             if d["id"] != device_id]
            if len(self._devices) == before:
                return False
            try:
                self._save_locked()
            except OSError:
                self._devices = previous
                raise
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

def make_hub_handler(input_handler, token, light, registry):
    # Light CLI calls may take seconds; they must not block mouse/keyboard input.
    lock=threading.Lock()
    class Handler(input_handler):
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
                    with lock:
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
                    with lock:
                        status = dev_light.status()
                except RuntimeError as exc:
                    self._send(502, json.dumps(
                        {"ok": False, "available": True,
                         "error": str(exc)}))
                    return
                self._send(200, json.dumps(
                    {"ok": True, "available": True, "status": status}))
            else:
                super().do_GET()

        def do_POST(self):
            path = urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            self.close_connection = True
            if path in ("/event", "/diagnostic"):
                return super().do_POST()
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
