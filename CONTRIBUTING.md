# Changes with Muse and Codex

Canonical project: https://github.com/MightyMoshie/Mage-Hand

Use one branch per change, such as `muse/device-discovery` or
`codex/hub-litra-integration`. Fetch the current repository before starting.
Commit related source, tests, and notes together, then submit a pull request
with the trigger/problem, resulting behavior, checks run, and hardware limits.
Review and merge that change before deploying it for practical use.

A shared repository's branches and pull requests provide a common place for
both contributors' work. A fork is useful when a separate GitHub account lacks
write access; it can still open a pull request against this same repository.
Avoid transferring loose replacement files without their base commit/history.

Keep these behaviors in the review checklist when touching the remote:

- Stationary taps, relative sensitivity, absolute Screen map, and scroll strip.
- Held dragging, release/cancellation, and the server's disconnect lease.
- Phone Backspace, prediction/correction, and typing-context resets.
- Hub navigation and token propagation; Litra status, commands, and discovery.
- Explicit Bluetooth/network transport selection and no silent input fallback.
- Persistent state after failed writes or an upgrade.

Use the isolated checks in README. `smoke-ui.py` starts a temporary dry-run
server and fake light, so test clicks and typing do not control the desktop.
The real `verify.py` server also explicitly selects `--dry-run`. Never infer
that input tests are harmless just because a previous VM lacked evdev.

Distinguish stub/browser results from actual iPhone, Bluetooth, Wayland, and
physical-light results. Record the relevant device/connection and reproduction
steps for a practical failure. The optional BLE input path remains experimental.

Keep access tokens, QR images containing them, device registries, pairing keys,
and local configuration out of commits. The test suites generate temporary
credentials. Leave the running deployment separate from the review checkout;
switch it deliberately after review, retaining a route back to the working copy.

Reference workflow: https://docs.github.com/en/get-started/using-github/github-flow
