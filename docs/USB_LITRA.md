# USB Litra Beam setup and validation

## Connection and driver

The tested light is a Logitech Litra Beam connected over USB, ID `046d:c901`.
USB is sufficient; it does not need to be paired to the PC over Bluetooth.
The Go driver originally documented by this project selects `046d:b901`, so it
does not cover this connected USB identity without additional support.

[litra-rs](https://github.com/timrogers/litra-rs) supports this USB model and real
state read-back. Install its official release for your platform or use its
documented package installation. Version v3.3.0 was tested on Debian; its Linux
amd64 release asset had this SHA-256, matching the GitHub release asset digest:

```text
5b25aeb4abd22a7ee202c53a213294b8ba412788dcc177f0b4847e0b295f988d
```

The release binary is an external dependency and is not committed here. Use a
version compatible with the JSON/CLI interface and verify the relevant asset
for your platform rather than reusing this hash for a different download.

`tools/litra-rs-ctl.py` maps Mage-Hand's existing litra-ctl interface onto
litra-rs. It accepts `-list`, `-status`, `-device SERIAL`, `-on`/`-off`,
`-brightness 0..100`, `-temperature 2700..6500`, and
`-temperature-percent 0..100`. It only lists/selects standard Beam devices;
Glow/LX controls are not implemented by this adapter. Every write uses a
verified serial; ambiguous multiple-light selections are rejected.

Brightness preserves the existing scale: 0% is minimum light output (30 lm),
not power off; 100% is maximum output (400 lm). The adapter uses lumens to avoid
confusing that scale with litra-rs's percentage-of-maximum option. Temperature
is rounded to the supported 100 K steps. Read-back must match requested values
before a change is reported successful. The driver update check is disabled
inside the adapter to keep light API calls local and bounded.

## Access permissions

The light's HID node was root-owned and mode 600 on the tested installation.
The repository includes a rule limited to this vendor/product:

```sh
sudo install -m 644 packaging/70-mage-hand-litra.rules /etc/udev/rules.d/70-mage-hand-litra.rules
sudo udevadm control --reload-rules
```

Reconnect the USB light to apply the active-desktop-session `uaccess` rule.
For the already-connected test node, a per-user ACL was applied as well. Do not
copy that transient `hidraw` number to another machine: it can change on replug.
This rule does not grant world-writable access or alter other HID devices.

## Mage-Hand configuration

Set these environment variables in the server's user-service configuration:

```ini
[Service]
Environment="LITRA_CTL=/absolute/path/to/Mage-Hand/tools/litra-rs-ctl.py"
Environment="LITRA_RS_BIN=/absolute/path/to/litra"
```

Use a systemd drop-in with `systemctl --user edit phone-remote`, then reload
and restart the service. The adapter must be executable. Adjust the service's
`ExecStart`/`WorkingDirectory` if switching to a different checkout. Keep the
existing access token and stop the old instance before reusing port 8765.
The tested deployment retained its previous unit and made a reversible override.

Read-only checks:

```sh
LITRA_RS_BIN=/path/to/litra tools/litra-rs-ctl.py -list
LITRA_RS_BIN=/path/to/litra tools/litra-rs-ctl.py -device YOUR_SERIAL -status
```

Open the phone hub, scan, and add the light. Registration is saved under the
node user's configuration directory, not committed to Git. On/off, brightness,
and temperature are available on its hub tile and the remote page. Both panels
populate sliders from the returned physical status rather than fixed defaults.

## December 5 validation results

- Merged main `28a4729`: 49 HTTP/hub checks, six integration checks, input
  recorder tests, BLE protocol tests, and mobile remote/hub/simulated-BLE suites
  passed. These test instances used fake devices and dry-run input.
- USB adapter: seven contract tests passed, covering listing, state, scaling,
  explicit targeting, ambiguous selection, invalid commands, and ignored writes.
- Real light: USB discovery and hub registration passed. Device/global status,
  low-brightness power on/off, brightness, and temperature commands passed;
  a separate driver query confirmed the resulting hardware values.
- The original off/140-lumen/2700 K state was restored exactly in a cleanup
  step after the test.
- All 20 native Wayland input checks passed against the activated service:
  clicks, scrolling, navigation keys, typing, relative/absolute motion, held
  drag, automatic release, and predictive correction.

The real light test does not test phone-to-PC Bluetooth. That separate optional
transport still has unresolved physical pairing/reconnect/latency reports.
