# Phone Remote — phone as keyboard + touchpad over Tailscale

No app install needed: a Python server on the PC serves a phone web page
and injects mouse/keyboard events. Open the page in the phone browser.

Files:

- `server.py` — serves the phone page, validates and injects events.
- `hub.html` — the Mage Hand home page: "This PC" tile, one tile per
  registered device, and an Add tile with a discovery sheet.
- `devices.json` — the device registry (created on first add; see Hub).
- `remote.html` — the phone UI: touchpad, phone keyboard input, click
  and special-key buttons.
- `show-url.py` — prints the private connection link (contains the
  token, so the server never logs it itself).
- `phone-remote.service` — user systemd unit (starts at login, retries
  after 10 s). Install with the commands below.
- `verify.py` — server regression checks (routing, auth, validation,
  dispatch). Run: `python3 verify.py`
- `CHANGELOG.md` — the Debian deployment record (kept with the project
  on the PC; summarized below).

## Setup on the Debian box

1. Copy the files to one folder, e.g. `~/phone-remote/`.

2. Pick an input backend (the server auto-detects, in this order):
   - **evdev/uinput — recommended, works on Wayland and X11.** It
     creates two virtual devices, `Phone Remote Mouse` and
     `Phone Remote Keyboard`.
     `sudo apt install python3-evdev`
     Access to `/dev/uinput` is required. On the deploying machine this
     was already granted by an existing Steam udev rule, so no
     input-group membership or udev change was needed — but on other
     machines `sudo usermod -aG input $USER` plus a logout/login is
     the usual route.
   - **xdotool — X11 only, won't work on Wayland:**
     `sudo apt install xdotool`
   - If neither is available, the server still runs in log-only dry-run
     mode so you can verify the phone UI and network path. Pass
     `--require-evdev` to make it fail visibly instead (recommended
     for the service, so a missing backend can't silently do nothing).

3. Make sure Tailscale is up on the box, then run:
   `python3 server.py --require-evdev`
   It prints the listen address and backend, but **not** the private
   link. Get the link with:
   `python3 show-url.py`
   Open that URL on the phone, or make a QR code from it:
   `qrencode -t ansiutf8 "$(python3 show-url.py)"` and scan it with
   the phone camera. Set the QR image to mode `600` — it contains the
   token, so treat it as a password.

4. Optional: run it as a user service so it survives reboots:
   ```
   cp phone-remote.service ~/.config/systemd/user/
   # edit ExecStart path inside it to your folder first
   systemctl --user daemon-reload
   systemctl --user enable --now phone-remote
   systemctl --user status phone-remote
   journalctl --user -u phone-remote -n 40 --no-pager
   ```

5. Use it: drag on the pad to move the mouse, tap for left click,
   two-finger drag to scroll, two-finger tap for right click. Tap the
   typing field to bring up the phone keyboard; its Backspace deletes
   in the focused PC application.

## Mage Hand Hub

The private link now opens a home page instead of going straight to
the touchpad. The page shows your connections:

- **This PC** — opens the touchpad/keyboard remote (`/remote.html`).
- **One tile per registered device** — a Litra tile has the same
  on/off, brightness, and temperature controls as the remote page.
  A device with no driver yet gets an honest tile ("No driver yet"),
  never fake controls.
- **Add (+)** — opens a discovery sheet. Tap **Scan for devices** and
  the node scans what it can see; tap **Add** on a result to save it.
  With no devices yet, the Add tile is the big one on the page.

The node idea: the PC/Mac running the server does the actual
Bluetooth/WiFi talking; the phone is only the remote. That matters
because iOS Safari has no Web Bluetooth — the phone can't scan or
pair anything itself.

How to add a device:

1. Make sure the device is paired to (Bluetooth) or plugged into
   (USB) the node — the light must be paired to the server's host,
   not to the phone. If it is currently paired to another machine
   (e.g. for G HUB), re-pair it here.
2. Open the hub, tap **+**, tap **Scan for devices**.
3. Tap **Add** on the result. Litra lights are verified against
   `litra-ctl -list` when the tool is installed; a light can still
   be added before litra-ctl is installed, and its tile shows it as
   unavailable until the tool is there.

Devices are stored in `devices.json` next to `server.py`
(`{id, name, kind, address, driver}`); a missing or corrupt file
just starts empty, and saves are atomic. `PHONE_REMOTE_DEVICES_FILE`
overrides the path.

Endpoints (all token-gated, same token as `/event`):
`GET /devices`, `POST /devices` (add `{kind, name, address}`; kinds
`litra` and `ble`), `DELETE /devices/<id>`,
`GET /devices/<id>/status`, `POST /devices/<id>/command` (Litra:
same body as `/light`), `POST /devices/discover` (litra-ctl `-list`
plus a 5 s BLE scan when the optional `bleak` package is installed;
a failing scanner is reported in `scanned`, never a crash).

## Litra Beam light tile

The phone page has a Litra Beam section (on/off, brightness, color
temperature) that talks to the light through the server — the phone
can't reach the light directly, since iOS Safari has no Web Bluetooth.

Setup on the box running the server:

1. Install `litra-ctl` from the go-litra-beam project (prebuilt
   binaries in its releases; docs at
   https://pkg.go.dev/github.com/jslay88/go-litra-beam) and make sure
   it is on PATH. If it lives elsewhere, set `LITRA_CTL` to its path.
   If several lights are visible, set `LITRA_DEVICE` to the serial of
   the one to control (`litra-ctl -list` shows serials).
2. Pair the light to this box over Bluetooth, or plug it in over USB.
   The light talks to one host — if it is currently paired to another
   machine (e.g. for G HUB), re-pair it here.
3. Restart the server. It prints `Litra light: available` at startup
   and the tile appears on the phone page automatically. If it prints
   `not configured`, the tile stays hidden and the keyboard/touchpad
   keep working.

How it works: `POST /light` (token-gated, same token as `/event`)
takes `action` (`on`/`off`), `brightness` (0–100), and one of
`temperature_k` (2700–6500) or `temperature_percent` (0–100);
`GET /light/status` returns the light's real state. Sliders send on
release, so a drag is one request.

## What changed in v2 (from the Oct 30 Debian changelog)

- **Clicks actually land:** the first version sent button down+up in one
  frame and Wayland dropped them. Clicks now hold 40 ms between press
  and release, with release in a `finally` block.
- **Private-link routing:** the page now loads on `/?token=...` (the
  first version compared the whole URL against `/` and rejected it).
- **Token gates health checks too**, compared in constant time, and the
  private URL is never written to logs.
- **Validation before injection:** allowed keys/buttons only, movement
  limits, text-length limits; invalid requests are rejected, and backend
  calls are serialized under one lock.
- **Ordered phone queue:** requests go out one at a time, adjacent
  pending move/scroll events combine, and a failure discards stale
  pending input instead of replaying it.
- **Touchpad:** 450 ms tap window, fractional movement preserved (no
  dropped small movements), fractional scroll accumulated into wheel
  steps, max finger count kept through staggered lifts, leftover
  single-finger movement suppressed after a two-finger scroll, pinch
  judged by individual finger travel, canceled touches produce no click.
- **Phone keyboard Backspace:** the typing field always holds an
  invisible zero-width character so iOS deletion always has a target;
  handled via cancelable `beforeinput`, fallback `input` deletion, and
  keydown. Smart punctuation is normalized and accented Latin text
  simplified; only supported ASCII is translated.

## Security notes

- The server binds to the **tailnet IP only** by default — not exposed
  to the LAN or internet. `--host 0.0.0.0` overrides this; don't.
- Every `/event`, `/health`, `/light`, and `/devices` request must
  carry the token. The token is generated once and stored in
  `~/.config/phone-remote/token` (mode 600).
- Anyone with the token can drive the machine's keyboard and mouse. For
  extra lockdown, a Tailscale ACL can restrict which device may reach
  port 8765.

## Troubleshooting

- `Could not find a tailnet IP` — Tailscale isn't up on the box, or
  pass `--host` explicitly (e.g. `--host 127.0.0.1` for local testing).
- Page loads but events are rejected — the URL must include the token
  (open the exact link from `show-url.py`, or re-scan the QR code).
- `evdev backend unavailable` / permission error on `/dev/uinput` —
  install `python3-evdev` and check `/dev/uinput` access (input group
  or a udev rule), then log out/in.
- Mouse doesn't move under Wayland with xdotool installed — that's the
  X11-only backend; use the evdev backend instead.
- Buttons work but clicks don't register — that's the v1 single-frame
  click bug; make sure you're running the v2 server.

## Current limits

No remote screen feed. Text assumes a US keyboard layout; emoji and
non-Latin characters are skipped. Device control is Litra-only for
now — a BLE device with no driver gets a tile that says so, and BLE
scanning needs the optional `bleak` package on the node.

## What was verified

- **On the Debian box (Oct 30, per the changelog):** 15 native Wayland
  input checks passed (all clicks, both scroll directions, 8 special
  keys, mixed-case typing, pointer movement), plus mobile-browser smoke
  tests in Chromium with iPhone emulation. The final fixes were tested
  on Debian and in mobile emulation; **their behavior on physical
  Safari still needs a refreshed-page test** (refresh the page in
  Safari to load the v2 page).
- **On a test VM (Dec 4, this workspace copy):** `verify.py` passes
  **49/49** — routing, token gating, validation, and dispatch for the
  remote, the Litra tile, and the Hub device registry (discover/add/
  command/status/delete against a stub litra-ctl, plus graceful
  degradation for a missing binary and a corrupt registry file).
  Python compile and JavaScript syntax checks also passed. Real evdev
  injection can't be exercised there — the Debian box remains the
  authority for input behavior, and a real light is still needed to
  prove the Litra tile end to end.
