# Phone Remote change log

## USB Litra validation — December 5, 2026

Pulled merged main at 28a4729 and reran the complete software suite. Real
hardware then exposed a missing path: the connected USB Beam is `046d:c901`,
while the documented Go driver selects `046d:b901`.

- Added `tools/litra-rs-ctl.py`, a compatibility adapter for maintained litra-rs
  USB control. It preserves the existing CLI/API shape, targets exactly one
  Beam serial, keeps the existing percentage-to-lumens scale, and verifies
  changes by read-back. Seven hardware-free adapter tests cover these rules.
- Added a c901-only uaccess rule. No Bluetooth pairing is required for USB.
- Serialized light status and writes together, independently of input traffic.
- Updated both light panels to reflect actual status values in their sliders,
  with browser regressions using non-default light settings.
- Activated the merged application plus this USB adapter using a reversible
  user-service override. The token and private HTTP/HTTPS links were retained.
- Physical hub API discovery/registration, on/off, brightness, and temperature
  passed with independent USB read-back. Restored the initial off/140 lm/2700 K
  state. All 20 native Wayland input checks passed on the updated service.

Bluetooth protocol and simulated browser tests pass, but this USB validation
does not establish physical phone-to-PC Bluetooth reliability.

## Hub / Debian controls integration — December 5, 2026

Prepared on `codex/hub-litra-integration` from `322fbaa`; Muse can review and
merge these changes into the canonical Mage-Hand repository.

- Preserved the later relative/absolute touchpad modes, DPI sensitivity,
  left/right scroll strip, hold-to-drag and automatic release lease, predictive
  corrections, typing context, and phone Backspace alongside the new hub.
- Split device/Litra routing into `hub.py`, inheriting the input handler's
  authentication/routing protections and retaining geometry in health replies.
  Light calls no longer share the pointer/keyboard lock.
- Fixed real litra-ctl discovery: parse `Serial Number: …, Path: …` rows,
  exclude headings/paths, support older bare serials, and remove duplicates.
- Preserve registry state after failed saves; store state under the user config
  directory and retain a fallback for existing adjacent devices.json files.
- Added optional BLE input transport and its existing protocol regressions.
  BLE is still experimental; no stable-phone or radio-latency claim is made.
- Keep the hub in a private JavaScript scope to tolerate browser-injected names.
- Added explicit `--dry-run` mode. Regression/browser suites use temporary
  tokens, fake lighting, isolated registries, and no physical BLE discovery.
- Added branch/review guidance and a handoff for practical testing with Muse.

No production service, pairing, physical light, or public main branch was
changed by these local integration tests.

## Mage Hand Hub v1 — December 4, 2026

The private link now opens a home page instead of going straight to
the touchpad: a "This PC" tile (touchpad/keyboard remote), one tile
per registered device, and an Add (+) tile with a discovery sheet.
The PC/Mac running the server is the "node" — it does the actual
Bluetooth/WiFi talking; the phone is only the remote (iOS Safari has
no Web Bluetooth, so the phone can't scan or pair anything itself).

- `hub.html` (new): home page in the same dark styling as
  remote.html. "This PC" links to `/remote.html?token=...` (built in
  JS from the URL token). Litra tiles have On/Off, brightness and
  temperature sliders, and a live status line. A device with no
  driver yet gets an honest "No driver yet" tile, never fake
  controls. The Add tile is prominent when no devices are registered.
  The discovery sheet has a Scan button and a results list; tapping
  Add saves the device. Names are rendered with textContent, never
  innerHTML (they come from user input and BLE advertisements).
- `server.py`: `DeviceRegistry` for devices.json ({id, name, kind,
  address, driver}; tolerant load, atomic save via temp + os.replace,
  `PHONE_REMOTE_DEVICES_FILE` override); new token-gated endpoints
  `GET /devices`, `POST /devices`, `DELETE /devices/<id>`,
  `GET /devices/<id>/status`, `POST /devices/<id>/command`,
  `POST /devices/discover` (litra-ctl `-list` plus an optional 5 s
  bleak BLE scan; a failing scanner is reported in `scanned`, never
  a crash). `LitraLight.list_serials()` added; the device endpoints
  share the same LitraLight driver as `/light` (constructed per
  device with `-device <serial>`), and `/light` now goes through a
  shared `_light_kwargs` helper — no duplicated litra-ctl logic.
  `/` now serves hub.html; `/remote.html` keeps serving the remote
  page. GET /devices is an in-memory read and never blocks on a
  driver. Litra serials are verified against `litra-ctl -list` on
  add when the tool is present; adding before litra-ctl is installed
  is allowed and the tile shows unavailable.
- `verify.py`: hub page checks (GET / serves the hub, /remote.html
  serves the remote), plus 23 new device checks (token gating,
  discover finds the stub light, BLE scan reported unavailable
  without bleak, unknown-serial and bad-kind rejections, add/list/
  command/status/delete round trip, "no driver yet" for BLE,
  devices.json saved atomically, stub log got the `-device` command,
  corrupt/missing registry loads as empty). Full run: **49/49
  passed**. Python compile and JavaScript syntax checks (hub.html
  and remote.html) also passed.
- `README.md`: Hub section (node idea, how to add a device, pairing
  note, endpoint list); security note and limits updated for the hub.

Deployment (not done yet — workspace copy only): copy `server.py`,
`hub.html`, and `remote.html` to
`/home/moshie/Projects/Adam/work/phone-remote` on the Debian box
(`devices.json` is created on first add — do not copy the test one;
there is none in this workspace copy), restart the service
(`systemctl --user restart phone-remote`), refresh the phone page.
litra-ctl stays as before. Open: real-light test once the Beam is
paired to the box; install bleak on the box if BLE scanning is
wanted; Hue BLE driver as the next driver.

## Litra Beam tile — December 4, 2026

Added a Litra Beam section to the phone page (on/off, brightness
0–100%, color temperature 2700–6500 K) plus `POST /light` and
`GET /light/status` on the server, driven by the `litra-ctl` CLI
(go-litra-beam), which controls the Beam over USB or Bluetooth. This
is the first device tile for Mage Hand's wider direction: the phone
as a remote for anything with a WiFi or Bluetooth signal, with the
server as the hub (iOS Safari has no Web Bluetooth, so the phone
can't reach the light directly).

- `server.py`: `LitraLight` driver (argv list, no shell, 10 s timeout,
  litra-ctl errors surfaced truncated); `validate_light` (action,
  brightness, one temperature form, at least one field); `/light`
  and `/light/status` routes, token-gated like `/event`; `/health`
  reports `light_available`; the same lock serializes light calls
  with input events. Config via `LITRA_CTL` (binary path) and
  `LITRA_DEVICE` (light serial, optional). If the binary is missing,
  the light endpoints report "light not configured" and the tile
  stays hidden — the keyboard/touchpad are unaffected.
- `remote.html`: Litra section with On/Off buttons, brightness and
  temperature sliders (labels update live, command sent on release),
  and a status line showing the light's real state read back after
  each command. The section is hidden until `/health` says a light
  is configured.
- `verify.py`: 13 new light checks (token gating, validation
  rejections, command dispatch to a stub litra-ctl, graceful
  degradation when the binary is missing). Full run: **26/26 passed**.
  Python compile and JavaScript syntax checks also passed.
- `README.md`: Litra setup section (install litra-ctl, pair the
  light to the server's host, restart).

Deployment (not done yet — workspace copy only): copy `server.py`
and `remote.html` to `/home/moshie/Projects/Adam/work/phone-remote`
on the Debian box, install `litra-ctl` on the box, restart the
service (`systemctl --user restart phone-remote`), refresh the phone
page. Open: which host the Beam is paired to now (Beam vs Beam LX
unconfirmed), and a real-light test once it is paired to the box.

Date: October 30, 2026 (America/Los_Angeles)

Project location: `/home/moshie/Projects/Adam/work/phone-remote`

## Result

Installed the phone keyboard and touchpad prototype on Debian 13 with KDE
Wayland, enabled it as a user service, generated a connection QR code, and
fixed mouse clicks, touch gestures, and phone-keyboard Backspace.

The service listens at `100.92.252.40:8765` on the Tailscale interface.
The original files in Downloads were left unchanged.

## Debian installation

- Installed Debian's `python3-evdev` package, version `1.9.1-1`.
- Confirmed the existing Steam udev rule grants the active desktop user
  access to `/dev/uinput`. No input-group membership or udev changes were needed.
- Created separate virtual devices named `Phone Remote Mouse` and
  `Phone Remote Keyboard`.
- Installed and enabled `~/.config/systemd/user/phone-remote.service`.
  It runs as the current user, starts at login, and retries failures after
  10 seconds. No reboot or logout was needed.
- Added `--require-evdev` so the service fails visibly if real input is
  unavailable instead of silently falling back to dry-run mode.
- Applied service restrictions including `NoNewPrivileges`, a restrictive
  file creation mask, and filesystem protections.
- Left the existing Tailscale Serve configuration on port 8443 unchanged.

## Server and request handling

- Fixed page routing to accept the private connection URL containing
  `?token=...`; the prototype compared the entire URL with `/` and rejected it.
- Required the token for both input events and health checks, using
  constant-time comparison.
- Kept the token file at mode `600` and omitted the private URL from service
  logs. Added `show-url.py` to display it when requested.
- Added request-size and event validation: allowed keys/buttons, integer
  movement limits, and text-length limits. Invalid requests are rejected
  before input injection.
- Serialized backend input operations so concurrent requests cannot
  interleave keyboard modifiers or mouse button state.
- Added connection timeouts and response headers for cache prevention,
  referrer suppression, MIME handling, and content security.
- Replaced parallel phone requests with an ordered queue. Adjacent pending
  movement/scroll events are combined; failures discard stale pending input.

## Mouse click repair

The initial native desktop test received keyboard and scroll events but no
left, middle, or right clicks, despite successful HTTP responses.

The prototype sent mouse button down and up together in a single frame with
no hold time. Changed clicks to:

1. Send button down and synchronize the input frame.
2. Hold for 40 milliseconds.
3. Send button up and synchronize again, including release in a `finally` block.

After this change, the native Wayland test receiver captured both press and
release for all three mouse buttons.

## Touchpad improvements

- Increased the tap recognition window from 250 to 450 milliseconds.
- Preserved fractional movement instead of dropping small finger movements.
- Preserved fractional scroll movement and accumulated it into wheel steps.
- Kept the maximum finger count during a gesture, including staggered finger
  lifts, so a two-finger tap remains a right click.
- Prevented leftover single-finger movement after a two-finger scroll.
- Measured individual finger travel so a pinch does not become a right click
  when its midpoint stays still.
- Handled canceled touches without generating clicks.
- Added `touch-action: manipulation` to buttons.

## Phone keyboard and Backspace

The original typing field cleared itself after each input. On iOS, an empty
field may produce no deletion event when the keyboard's Backspace is pressed.

- Added an invisible zero-width character behind the caret so deletion
  always has a local target. This character is removed from outgoing text.
- Handled cancelable `beforeinput` deletion, fallback `input` deletion, and
  keyboard Backspace events.
- Reset the typing field and caret after typing or deleting, allowing
  repeated Backspace presses between characters.
- Preserved composition handling and keyboard Enter support.
- Added a visible label: “Phone keyboard · tap to type and delete”.
- Removed the separate on-screen Backspace button as requested.
- Restricted character-to-key translation to supported ASCII key codes,
  normalized smart punctuation, and simplified accented Latin text.

## Connection QR code

- Generated `remote-qr.png` locally with `qrencode`.
- Decoded the generated image with OpenCV and verified that it exactly
  matches the private connection link.
- Set the image permissions to mode `600`.
- The link and QR code remain valid after these fixes because the token
  and listening address were retained.

The QR code contains the access token. Treat it as a password and keep it
private. This change log intentionally excludes the token.

## Verification

### Native Wayland desktop: all 15 checks passed

`check-desktop.py` opens temporary fullscreen GTK test windows and captures
real input sent through the running HTTP service:

- Left, middle, and right clicks: 3 checks.
- Scrolling in both directions: 2 checks.
- Escape, Tab, Enter, Backspace, Left, Up, Down, and Right: 8 checks.
- Mixed-case typing with digits and shifted punctuation: 1 check.
- Pointer movement: 1 check.

The harness waits for service readiness before opening its windows; systemd
can report a service started before its input devices finish initializing.

### Mobile browser smoke tests: passed

`check-ui.py` uses Chromium with iPhone emulation and intercepts input
requests so browser tests do not control other desktop apps. It checks:

- Every displayed button using touch input.
- Typing, Enter, and repeated keyboard Backspace.
- iOS-style `beforeinput` deletion and fallback deletion events.
- Slow taps, fractional movement, movement without accidental clicks,
  and canceled gestures.
- Two-finger taps, scrolling both ways, finger transitions, and pinch handling.
- Authentication rejection, mobile layout, and JavaScript errors.

### Server checks: passed

`verify.py` checks private-link routing, authentication, invalid requests,
event dispatch, recorded keyboard translation, and small live mouse writes.
Python compilation and JavaScript syntax checks also passed during setup.

The user confirmed that the iPhone connection works and that Escape, Tab,
Enter, the original on-screen Backspace, and arrows worked. The final fixes
were tested on Debian and in mobile emulation; their behavior on physical
Safari still needs the user's refreshed-page test.

## Files added or updated

- `server.py`: input backend, click repair, validation, authentication, and routing.
- `remote.html`: phone interface, event queue, gestures, and keyboard deletion.
- `phone-remote.service`: service configuration.
- `install-user.py`: user-service installation and enablement.
- `show-url.py`: private connection link display.
- `remote-qr.png`: private connection QR code.
- `verify.py`: server and input regression checks.
- `check-ui.py`: mobile browser smoke tests.
- `check-desktop.py`: actual Wayland input capture tests.
- `README.md`: setup, operation, troubleshooting, and test notes.
- `CHANGELOG.md`: this record.

## Using the updated remote

1. Refresh the remote page in Safari to load the keyboard and gesture changes.
2. Keep Tailscale connected on both devices and the PC awake and logged in.
3. Tap the phone typing field to open its keyboard; use its Backspace to
   delete text in the focused PC application.

Print the current private link:

```sh
/usr/bin/python3 /home/moshie/Projects/Adam/work/phone-remote/show-url.py
```

Manage the service:

```sh
systemctl --user status phone-remote
systemctl --user restart phone-remote
systemctl --user stop phone-remote
journalctl --user -u phone-remote -n 40 --no-pager
```

Current limits: input control only, with no remote screen feed; text assumes
a US keyboard layout; emoji and non-Latin characters are skipped.
