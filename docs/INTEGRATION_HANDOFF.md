# Hub and Litra integration handoff

Prepared December 5, 2026 for the user and Muse.

Follow-up: merged main at 28a4729 was tested on the actual Debian PC. USB light
and all 20 native input checks now pass using the additional compatibility
adapter described in [USB_LITRA.md](USB_LITRA.md). The remaining hardware limits
below describe the original integration handoff, before this follow-up.

Base: `322fbaae030c0034133d5d7bc37ff4933784fe44` on `main`.
Branch: `codex/hub-litra-integration`.

## Result

The hub, persistent device registry, and Litra controls coexist with the later
Debian touchpad features. Device routing is in `hub.py`; `server.py` retains the
tested input engine and wraps its handler with the hub. The phone's touchpad
page retains its settings and gestures and includes the light section. Root
`/` is the hub; `/remote.html` is the input page. Both navigation directions
retain the token.

The optional BLE input files are included, with the current distinct service
UUID `19d10011-e8f2-537e-4f6c-d104768a1214`. The bridge uses the shared token and
loopback input service. Configure the adapter by MAC address in its optional
unit; neither stable physical iPhone reconnect behavior nor fast-mode latency
has been established. Do not enable it as part of a routine HTTP deployment.

## Practical issues corrected

The real litra-ctl list command includes a heading and labeled serial/path
rows. The previous driver passed entire lines as serials and its stub concealed
the mismatch. Discovery now extracts serials, and the stub uses the real format.
The actual CLI source was inspected here:
https://github.com/jslay88/go-litra-beam/blob/main/cmd/litra-ctl/main.go

Litra subprocess work uses a separate lock, so a stalled light cannot hold up
mouse/keyboard requests. Device saves retain the previous in-memory state on
failure. The user-config registry location works with restricted service
installations; existing adjacent registries are read as a non-destructive
fallback and written to the new location on their next successful edit.

## Validation

```sh
python3 verify.py
python3 verify-integration.py
python3 verify-input.py
python3 verify-bluetooth.py
node benchmark-bluetooth.js
python3 smoke-ui.py
```

The hub/server suite has 49 checks. Integration checks cover actual CLI listing
shape, registry failures and upgrade fallback, and independent light/input
requests. Recorder tests cover input validation, text translation, drag leases,
and normalized positions. Browser suites cover the hub/light flow and all the
preserved controls, plus simulated BLE setup, motion, failures, and offline
input. Python/inline JavaScript syntax is checked separately. The Node benchmark
uses simulated delays and is not a radio measurement.

Playwright/Chromium and evdev/DBus/GI are development-test dependencies; see
README for which tests need them. `PHONE_REMOTE_CHROMIUM` selects a custom
Chromium executable. The isolated runner takes care of ports, fake devices,
temporary credentials, and cleanup. Production services were not restarted.

## Remaining practical checks

The Litra is currently on another machine or not connected to this Debian PC.
The Debian host has no litra-ctl or optional bleak package installed. Connect
the light to the intended node, install a CLI version supporting `-status`, and
give that user's process the required hidraw access. Then check discovery,
device add/remove, actual on/off, brightness, color temperature, unplug/replug,
and persistence. Those hardware results must be reported separately from stubs.

The source light driver supports Litra Beam; other light models need their own
verified device identifiers/protocol support. Generic BLE tiles still have no
control driver. The phone-to-PC BLE remote is distinct from PC-to-light control.

Before deployment, update unit executable paths for the chosen checkout.
Existing Tailscale HTTPS endpoints forward to loopback 8765; the integrated
server preserves that listener. Retain the working installed source and token.
Stop the old input service before binding its port from a new checkout. Check
real input permission, authenticated health, hub load, and mobile gestures after
switching. Do not copy the previous machine's HTTPS hostname or adapter address
into a different deployment.

Muse can review/apply the provided Git patch on a fresh branch based on the base
commit, run these checks, and update the public repository through a pull
request. The existing public `main` and the live Debian service are unchanged.

For the supplied one-commit patch:

```sh
git switch -c review/hub-litra 322fbaae030c0034133d5d7bc37ff4933784fe44
git am /path/to/mage-hand-hub-litra-integration-2026-12-05.patch
```

The accompanying `.bundle` is a portable Git copy of the integration branch and
its history. It can be inspected with `git bundle verify FILE.bundle`, or fetched
into a review branch with `git fetch FILE.bundle codex/hub-litra-integration:review/hub-litra`.
Use either transfer method; do not apply both copies of the same changes.
