# linkONE

Use your Android phone as a wireless trackpad and keyboard for your Linux PC.
Offline-first (works over plain LAN Wi-Fi, no internet, no cloud), free, low latency, and
built so it never needs root.

```mermaid
flowchart LR
  subgraph Phone["Android phone (Chrome PWA)"]
    UI["Trackpad + keyboard UI<br/>gesture engine, batching"]
  end
  subgraph PC["Ubuntu PC (Wayland)"]
    S["Server (Python asyncio)<br/>auth, validation, rate limits"]
    E["Engine (C++)<br/>mechanism: /dev/uinput"]
    K["Kernel input subsystem"]
    C["linkone CLI"]
  end
  UI -- "WebSocket, 5-byte binary frames<br/>+ small JSON control messages" --> S
  S -- "Unix SOCK_SEQPACKET<br/>(same-uid only)" --> E
  E -- "uinput events" --> K
  C -. "Unix socket (local only)" .-> S
```

**Why two processes?** The server is the *policy* layer (who may do what, validate every
frame) and the engine is the *mechanism* layer (turn a validated command into a kernel
event). The engine is small and does no parsing of network data, so a bug in the network-facing
code cannot directly touch the input device.

## Requirements

Ubuntu 24.04+ (any systemd Linux with Wayland or X11 works in principle), `g++`, `make`,
`python3` 3.11+ with `python3-venv`. An Android phone with Chrome on the same Wi-Fi.

## Install (once)

```bash
./install.sh                  # builds the engine, makes a venv, installs + starts user services
system/install-system.sh      # the only sudo step: lets your login use /dev/uinput
# log out and back in once, so the new permission applies to your session
linkone doctor                # everything should say [ ok ]
```

## Trust the PC on your phone (once)

The page and the WebSocket are HTTPS/WSS, so tokens are encrypted on the Wi-Fi. For that the
phone must trust a small local certificate authority that linkONE creates on your PC.

```bash
linkone cert                  # creates the CA, prints its path and SHA-256 fingerprint
```

Copy `ca.crt` to the phone (USB, `adb push`, or a cloud drive; **not** a link on the network),
then *Settings -> Security -> Encryption & credentials -> Install a certificate -> CA certificate*
and check that the fingerprint matches. Android needs a screen lock for this and shows a
"network may be monitored" notice. The CA is limited to `linkone.local`, `localhost` and
private LAN addresses, so even a leaked CA file cannot vouch for a public website. The CA's
private key never leaves the PC (`~/.config/linkone/tls/`, mode 0600).

## Pair your phone

```bash
linkone pair                  # prints a QR code and a 6-digit PIN
```

Scan the QR code with the phone camera (or type the URL), enter the PIN. The phone remembers
the pairing. Tip: Chrome menu -> *Add to Home screen* gives you a one-tap shortcut.

## Daily use

The services start when you log in. Open the app on the phone and use it.

| Gesture | Action |
|---|---|
| one-finger drag | move the cursor |
| one-finger tap | left click |
| two-finger tap | right click |
| two-finger drag | scroll |
| tap, then touch and drag | click-and-hold drag |
| **Keyboard** button | on-screen keys, sticky Ctrl/Alt/Shift/Super, live or Send-at-once typing |

Tap the status bar to show latency numbers.

## Screen mirror (touch-screen mode)

Tap **Mirror**: the trackpad becomes a live picture of your PC screen, and you touch it like
a phone or a touch laptop:

| Gesture | Does |
|---|---|
| tap | left click right there |
| swipe with one finger | scroll (the content follows your finger) |
| long press (half a second), then lift | right click (the phone buzzes when it registers) |
| long press, then drag | drag or select with the button held |
| two-finger tap / two-finger drag | right click / scroll |

Prefer a touchpad feel? The **Touch: screen / Touch: pad** button switches style (remembered).
In *pad* style one finger only moves the pointer, a double tap clicks, double tap and drag
drags, a two-finger tap right-clicks, and resting a finger never clicks.

Buttons under the picture: **Lock touch** (fingers are ignored, handy when the phone is resting
in your hand), **Large**, **Full screen** (also turns the phone to landscape if the browser
allows) and **Close**. The first time, GNOME asks
on the PC which screen to share; allow it (it is remembered; `linkone mirror forget` undoes
that). While mirroring, GNOME shows its screen-sharing icon in the top bar.

```bash
linkone mirror test          # 5 s capture on the PC: shows frames/s and bandwidth
linkone mirror forget        # GNOME will ask again next time
```

Needs `python3-gi` and GStreamer with the PipeWire plugin (default on Ubuntu desktop);
`linkone doctor` checks it. Expect up to about 13 Mbit/s on a busy, text-heavy screen (1024 px wide, 15 fps): use 5 GHz Wi-Fi.

## Monitor

Tap **Monitor** for live CPU (total and per core), memory, temperature, battery, network speed,
disk and uptime. The PC only samples while the panel is open on a visible phone screen
(about 1.6 ms of CPU per second).

## Macro deck

`linkone macro init` writes `~/.config/linkone/macros.json` (mode 0600). Each entry has an `id`,
a `label` and exactly one of:

```json
{"macros": [
  {"id": "terminal", "label": "Terminal", "keys": ["ctrl+alt+t"]},
  {"id": "sig",      "label": "Signature", "text": "Best regards,\nMe"},
  {"id": "files",    "label": "Files",    "launch": ["nautilus", "--new-window"]},
  {"id": "close",    "label": "Close app", "keys": ["alt+f4"], "confirm": true, "hold_ms": 1000}
]}
```

`confirm: true` means hold the button until it fills: `hold_ms` long (1000 to 10000, default
1000). The PC enforces it, so a phone cannot shorten it. Power off and suspend always need 3 s. Edits are picked up without a restart;
`linkone macro check` tells you what is wrong if the phone says the file has an error.

## Managing it

```bash
linkone status                # server up? engine connected?
linkone devices               # paired phones and whether they are online
linkone revoke <id>           # unpair a phone (disconnects it immediately)
linkone qr                    # QR of the URL again (no PIN)
linkone cert                  # (re)create the certificate; shows the CA fingerprint
linkone macro init|list|check # macro deck: example file, list, validate
linkone doctor                # checks and the exact fix for each problem
journalctl --user -u linkone-server -f
systemctl --user restart linkone-server linkone-engine
./uninstall.sh [--purge]      # --purge also forgets paired phones
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| Phone says *engine offline* | `systemctl --user status linkone-engine`; usually `/dev/uinput` permission: run `system/install-system.sh`, then **log out and in**. |
| Phone cannot open the page (but `localhost` works) | Firewall. `sudo ufw allow from 192.168.1.0/24 to any port 8765 proto tcp` (use your subnet). Find it with `ip -4 route get 1.1.1.1`. |
| `linkone.local` does not open on Android | Normal: Android Chrome often cannot resolve `.local`. Use the QR code or numeric address. |
| Chrome says "Your connection is not private" | The CA is not installed on the phone (or the PC address changed and the server was not restarted). Run `linkone cert`, install `ca.crt`, restart `linkone-server`. |
| "No PIN is active" | Run `linkone pair`. |
| Pairing works but nothing moves after a reboot | The permission is granted per *login session*, so services start at login, not at boot. Log in at the PC. |
| Scrolling feels reversed | Two layers: the app's *Natural scrolling* switch **and** GNOME's own setting. Flip one. |
| Non-ASCII characters do not type | They use the GTK/IBus Ctrl+Shift+U shortcut, which only some apps support. |

## Security in one paragraph

No root; a one-time PIN pairs a phone and long-lived 256-bit tokens (stored only as hashes)
authenticate it afterwards; failures are rate-limited and locked out per IP; every input frame is
validated and clamped; a disconnecting phone can never leave a key stuck. **The connection is plain
HTTP**, so use it on a network you trust, not on public Wi-Fi. Details and limits:
[docs/threat-model.md](docs/threat-model.md).

## Repository layout

```
engine/    C++ daemon: uinput mechanism, SO_PEERCRED check, key-state bitset
server/    Python package linkONE: auth, WebSocket, static files, control socket, CLI
web/       the phone app (vanilla JS, no build step) and its Node tests
system/    udev rule, module config, systemd user units, root-needing installer
docs/      protocol.md (wire format = source of truth), threat-model.md
tools/     small test clients for the engine and the WebSocket
install.sh / uninstall.sh
LATENCY.md measurement log
```

## Develop and test

```bash
make -C engine                                    # build the engine
engine/engined --dry-run &                        # prints events instead of using the kernel
python3 -m venv .venv && .venv/bin/pip install -e 'server[dev]'
.venv/bin/python -m pytest server                 # server tests (auth, protocol, keymap, control, ...)
(cd web && node --test tests/*.test.mjs)          # gesture + keyboard logic
```

The keymap is cross-checked against `/usr/include/linux/input-event-codes.h`, and a
cross-language test makes sure every key the phone UI can send is accepted by the server.

## Roadmap

media/volume/lock via D-Bus -> macro deck -> live system monitor
-> local voice commands. See the protocol doc for how new message types slot in.
