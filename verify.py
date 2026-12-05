#!/usr/bin/env python3
"""Server regression checks for Phone Remote (stdlib only).

Starts server.py on localhost with a throwaway token file and checks:
private-link routing (?token=...), token gating on /event and /health,
validation rejections, and event dispatch. Does not inject real input
(the subprocess explicitly uses --dry-run, even on a desktop with evdev).

Also checks the Mage Hand Hub (v1): / serves hub.html, /remote.html
still serves the touchpad/keyboard page, and the device registry
endpoints against the stub litra-ctl — discover finds the stub light,
add/list/command/status/delete work, and a BLE device with no driver
gets an honest "no driver yet".

Usage:  python3 verify.py
Exit code 0 = all checks passed.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = 18765
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "verify-token-123"
CHECKS = []


def check(name, cond, extra=""):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {extra}")


def req(path, token=None, data=None, method=None):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["X-Remote-Token"] = token
    body = json.dumps(data).encode() if data is not None else None
    r = urllib.request.Request(BASE + path, data=body, headers=headers,
                               method=method or (
                                   "POST" if data is not None else "GET"))
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:  # noqa: BLE001 - surfaced as a failed check
        return 0, str(e).encode()


LITRA_STUB = '''#!/usr/bin/env python3
"""Stand-in for litra-ctl used by verify.py: logs argv, answers canned output."""
import sys
from pathlib import Path

log = Path(__file__).with_name("litra-ctl.log")
with open(log, "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")

args = sys.argv[1:]
if "-status" in args:
    print("Power: On")
    print("Brightness: 80%")
    print("Temperature: 5000K")
elif "-list" in args:
    print("Discovered Litra Beams:")
    print("Serial Number: aa:bb:cc:dd:ee:ff, Path: /dev/hidraw-test")
else:
    print("ok")
'''


def main():
    tmp = tempfile.mkdtemp(prefix="phone-remote-verify-")
    env = dict(os.environ, PHONE_REMOTE_TOKEN_FILE=os.path.join(tmp, "token"))
    Path(tmp, "token").write_text(TOKEN)
    # Stub litra-ctl so the light endpoints can be exercised with no
    # real light. The server finds it via LITRA_CTL.
    stub = Path(tmp, "litra-ctl")
    stub.write_text(LITRA_STUB)
    stub.chmod(0o755)
    env["LITRA_CTL"] = str(stub)
    # Keep the registry in the temp dir so the test never writes into
    # the workspace copy's devices.json.
    env["PHONE_REMOTE_DEVICES_FILE"] = os.path.join(tmp, "devices.json")
    # Discovery must stay simulated even when bleak is installed on the host.
    Path(tmp, "bleak.py").write_text("raise ImportError('Disabled in regression tests')\n")
    env["PYTHONPATH"] = tmp + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.Popen(
        [sys.executable, str(HERE / "server.py"),
         "--host", "127.0.0.1", "--port", str(PORT), "--dry-run"],
        cwd=HERE, env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True)
    try:
        # Wait for readiness (systemd can report started before init
        # finishes, so poll rather than assuming the first try works).
        for _ in range(50):
            code, _ = req("/health", token=TOKEN)
            if code == 200:
                break
            time.sleep(0.2)
        else:
            print("Server did not become ready.")
            return 1

        code, body = req("/")
        check("GET / serves hub page",
              code == 200 and b"Mage Hand" in body and b"Add" in body)
        code, body = req(f"/?token={TOKEN}")
        check("GET /?token=... serves hub page (private link routing)",
              code == 200 and b"Mage Hand" in body)
        code, body = req("/remote.html")
        check("GET /remote.html serves remote page",
              code == 200 and b"Touchpad" in body)
        code, _ = req("/health")
        check("GET /health without token rejected", code == 403)
        code, _ = req("/health", token="wrong")
        check("GET /health with wrong token rejected", code == 403)
        code, body = req("/health", token=TOKEN)
        check("GET /health with token ok",
              code == 200 and json.loads(body)["ok"])
        code, _ = req("/event", data={"type": "move", "dx": 5, "dy": -3})
        check("POST /event without token rejected", code == 403)
        code, _ = req("/event", token=TOKEN,
                      data={"type": "move", "dx": 5, "dy": -3})
        check("POST valid move accepted", code == 200)
        code, _ = req("/event", token=TOKEN,
                      data={"type": "click", "button": "side"})
        check("POST bad button rejected", code == 400)
        code, _ = req("/event", token=TOKEN,
                      data={"type": "key", "key": "f13"})
        check("POST bad key rejected", code == 400)
        code, _ = req("/event", token=TOKEN,
                      data={"type": "move", "dx": 99999, "dy": 0})
        check("POST oversized move rejected", code == 400)
        code, _ = req("/event", token=TOKEN,
                      data={"type": "type", "text": "x" * 1025})
        check("POST overlong text rejected", code == 400)
        code, _ = req("/event", token=TOKEN, data={"type": "bogus"})
        check("POST unknown type rejected", code == 400)
        code, _ = req("/event", token=TOKEN,
                      data={"type": "type", "text": "hi"})
        check("POST valid type accepted", code == 200)
        # ---- Litra Beam tile (stub litra-ctl) ----
        code, body = req("/health", token=TOKEN)
        check("GET /health reports light available",
              code == 200 and json.loads(body).get("light_available") is True)
        code, _ = req("/light/status")
        check("GET /light/status without token rejected", code == 403)
        code, body = req("/light/status", token=TOKEN)
        check("GET /light/status with token ok",
              code == 200 and b"Power: On" in body)
        code, _ = req("/light", data={"action": "on", "brightness": 80})
        check("POST /light without token rejected", code == 403)
        code, body = req("/light", token=TOKEN,
                         data={"action": "on", "brightness": 80})
        check("POST valid light command accepted", code == 200)
        code, _ = req("/light", token=TOKEN, data={"brightness": 150})
        check("POST bad brightness rejected", code == 400)
        code, _ = req("/light", token=TOKEN,
                      data={"temperature_k": 4000,
                            "temperature_percent": 50})
        check("POST both temperatures rejected", code == 400)
        code, _ = req("/light", token=TOKEN, data={"temperature_k": 2000})
        check("POST out-of-range temperature rejected", code == 400)
        code, _ = req("/light", token=TOKEN, data={})
        check("POST empty light command rejected", code == 400)
        code, _ = req("/light", token=TOKEN, data={"action": "dim"})
        check("POST bad light action rejected", code == 400)
        # ---- Hub device registry (stub litra-ctl) ----
        code, _ = req("/devices")
        check("GET /devices without token rejected", code == 403)
        code, body = req("/devices", token=TOKEN)
        check("GET /devices starts empty",
              code == 200 and json.loads(body).get("devices") == [])
        code, body = req("/devices/discover", token=TOKEN, data={})
        check("POST /devices/discover finds stub light",
              code == 200
              and any(d.get("kind") == "litra"
                      and d.get("address") == "aa:bb:cc:dd:ee:ff"
                      for d in json.loads(body).get("devices", [])))
        code, body = req("/devices/discover", token=TOKEN, data={})
        check("discover reports BLE scan unavailable without bleak",
              code == 200
              and json.loads(body).get("scanned", {}).get("ble") is False)
        code, _ = req("/devices", token=TOKEN,
                      data={"kind": "litra", "name": "Beam",
                            "address": "00:11:22:33:44:55"})
        check("POST /devices with unknown serial rejected", code == 400)
        code, _ = req("/devices", token=TOKEN,
                      data={"kind": "toaster", "name": "X", "address": ""})
        check("POST /devices with bad kind rejected", code == 400)
        code, _ = req("/devices", data={"kind": "litra", "name": "Beam",
                                        "address": "aa:bb:cc:dd:ee:ff"})
        check("POST /devices without token rejected", code == 403)
        code, body = req("/devices", token=TOKEN,
                         data={"kind": "litra", "name": "Beam",
                               "address": "aa:bb:cc:dd:ee:ff"})
        litra_id = (json.loads(body).get("device", {}).get("id")
                    if code == 201 else None)
        check("POST /devices adds stub light",
              code == 201 and litra_id is not None)
        code, body = req("/devices", token=TOKEN)
        check("GET /devices lists the light as available",
              code == 200 and any(
                  d.get("id") == litra_id and d.get("available") is True
                  for d in json.loads(body).get("devices", [])))
        code, body = req(f"/devices/{litra_id}/command", token=TOKEN,
                         data={"action": "on", "brightness": 80})
        check("POST device command accepted",
              code == 200 and b"Power: On" in body)
        code, body = req(f"/devices/{litra_id}/status", token=TOKEN)
        check("GET device status returns canned status",
              code == 200 and b"Power: On" in body)
        code, _ = req(f"/devices/{litra_id}/command", token=TOKEN,
                      data={"brightness": 150})
        check("POST device bad brightness rejected", code == 400)
        code, body = req("/devices", token=TOKEN,
                         data={"kind": "ble", "name": "Headphones",
                               "address": "AA:BB:CC:DD:EE:FF"})
        ble_id = (json.loads(body).get("device", {}).get("id")
                  if code == 201 else None)
        check("POST /devices adds BLE device",
              code == 201 and ble_id is not None)
        code, body = req(f"/devices/{ble_id}/command", token=TOKEN,
                         data={"action": "on"})
        check("BLE command returns no driver yet",
              code == 400 and b"no driver yet" in body)
        code, body = req(f"/devices/{ble_id}/status", token=TOKEN)
        check("BLE status returns no driver yet",
              code == 200 and b"no driver yet" in body)
        code, _ = req(f"/devices/{litra_id}", token=TOKEN, method="DELETE")
        check("DELETE device removes it", code == 200)
        code, body = req("/devices", token=TOKEN)
        check("GET /devices no longer lists it",
              code == 200 and all(
                  d.get("id") != litra_id
                  for d in json.loads(body).get("devices", [])))
        code, _ = req(f"/devices/{litra_id}", token=TOKEN, method="DELETE")
        check("DELETE unknown device is 404", code == 404)
        saved = json.loads(Path(tmp, "devices.json").read_text())
        check("devices.json saved atomically with remaining device",
              isinstance(saved, list) and len(saved) == 1
              and saved[0].get("id") == ble_id)
        log = Path(tmp, "litra-ctl.log").read_text()
        check("stub litra-ctl received the command",
              "-on -brightness 80" in log)
        check("stub litra-ctl got the device command with -device",
              "-device aa:bb:cc:dd:ee:ff -on -brightness 80" in log)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    # In-process check: a missing binary degrades gracefully instead of
    # breaking the server (the tile just stays hidden on the phone).
    import server as server_mod
    dead = server_mod.LitraLight(ctl=os.path.join(tmp, "no-such-litras"))
    check("LitraLight reports unavailable when binary missing",
          dead.available is False)
    try:
        dead.status()
        check("LitraLight raises when unavailable", False)
    except RuntimeError:
        check("LitraLight raises when unavailable", True)
    # In-process checks: a corrupt or missing registry degrades to an
    # empty list instead of crashing the server.
    corrupt = Path(tmp, "corrupt-devices.json")
    corrupt.write_text("{not json")
    reg = server_mod.DeviceRegistry(path=corrupt)
    check("corrupt devices.json loads as empty", reg.list() == [])
    missing = server_mod.DeviceRegistry(
        path=Path(tmp, "no-such-devices.json"))
    check("missing devices.json loads as empty", missing.list() == [])
    failed = [n for n, ok in CHECKS if not ok]
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
