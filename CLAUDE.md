# linkONE: project context for Claude Code

linkONE is an offline-first remote control for my Ubuntu 26 PC (GNOME, Wayland) from my Android phone over home Wi-Fi: trackpad, keyboard, and later more. Version 0.13.1. Owner: Soumitra (fresher CS engineer, targeting embedded / edge AI / ML-systems roles; this repo is also a portfolio project).

## Architecture (read this before changing anything)

```
phone (Chrome PWA, vanilla JS) --WebSocket :8765--> server (Python asyncio, POLICY)
                                   --Unix SOCK_SEQPACKET--> engine (C++17, MECHANISM, /dev/uinput)
`linkone` CLI --Unix control.sock--> server
```

- `engine/` C++ daemon `linkone-engined`: the only process that opens `/dev/uinput`. Single-threaded `poll()`, `SO_PEERCRED` same-uid check, bitset of held keys, `release_all()` on ANY client disconnect. `--dry-run` prints `EV type= code= value=` (suffix ` dev=abs` for the absolute-pointer device, Unit 12) instead of touching the kernel. Second uinput device "linkONE virtual touch pointer" (ABS_X/ABS_Y 0..65535) for touch-screen mode; `server/tests/test_engine.py` drives the built binary and checks protocol.h against protocol.py. Wire structs in `engine/protocol.h` (static_assert'ed sizes).
- `server/linkONE/` Python package: `ws_server.py` (WebSocket handler, rate limit, held-input tracking, session registry), `protocol.py` (validate/clamp/re-encode binary frames), `keymap.py` (US-QWERTY, server owns the layout), `auth.py` (PIN pairing, hashed tokens, lockout, revoke), `engine_client.py` (non-blocking SEQPACKET client, droppable moves vs queued key/button messages), `static.py` (serves `web/` with strict CSP), `system_actions.py` (lock/suspend/poweroff: fixed commands; `HoldGate` = server-timed 2.5 s hold), `mirror.py` (screen mirror relay: on-demand capture child process, one phone, latest-frame-wins, binary 0x10 JPEG frames), `capture.py` (SEPARATE process run with /usr/bin/python3: GNOME ScreenCast portal + GStreamer pipewiresrc -> JPEG; imports only stdlib + gi; `--source test` = test pattern), `monitor.py` (live stats from /proc and /sys, shared 1 s sample, push while subscribed), `macros.py` (macro deck from macros.json: keys/text/launch, no shell, fail-closed, 0600-only, per-macro `hold_ms` default 1000), `tls.py` (local name-constrained CA + server cert via the openssl CLI; `linkone cert`), `control.py` + `cli.py` (local management channel and `linkone` command), `paths.py`, `net.py`, `mdns.py`.
- `web/` phone app, no build step. Pure logic (`gestures.js`, `keyboard.js`) is Node-testable; DOM glue (`trackpad.js`, `keypanel.js`, `ws.js`, `app.js`) is covered by headless-Chrome tests.
- `system/` udev rule (uaccess), module config, systemd USER units, root-needing `install-system.sh`. `install.sh` / `uninstall.sh` are non-root.
- `docs/protocol.md` is the wire-protocol source of truth; `docs/threat-model.md` is the security model. Keep both in step with code.

Runtime paths: `$XDG_RUNTIME_DIR/linkone/{engine.sock,control.sock}` (dir 0700, sockets 0600); config `~/.config/linkone/devices.json` (0600, token hashes only); installed to `~/.local/bin`, `~/.local/share/linkone/{venv,web}`; units `linkone-engine.service`, `linkone-server.service` (start at LOGIN, not boot, because the uaccess ACL needs a local session).

## Non-negotiable principles

1. No root for services. Only `system/install-system.sh` uses sudo, idempotently.
2. LAN security: every connection authenticates first; never log secrets, tokens or PINs; never commit `devices.json`, `.test_token`, PIN files.
3. Hot path (MOVE/SCROLL) stays tiny and silent: 5-byte binary, no JSON, no logging.
4. Policy and mechanism stay separate. Validate at every boundary. Fail to a safe state (held keys always released).
5. Protocol stays frontend-agnostic and documented. Changing a message means updating `docs/protocol.md`, `protocol.h`, `protocol.py` and their tests together.
6. Zero daily friction (systemd user services, QR/URL, `linkone doctor`).

## Commands

```bash
make -C engine                                   # build engine
engine/engined --dry-run --socket /tmp/dry.sock  # ALWAYS pass --socket: default path would delete the real engine's socket
python3 -m venv .venv && .venv/bin/pip install -e 'server[dev]'
.venv/bin/python -m pytest server                # ~250 tests (auth, protocol, keymap vs kernel header, control socket, CLI, ...)
(cd web && node --test tests/*.test.mjs)         # 83 tests; Node 22 needs the explicit glob
./install.sh   /  ./uninstall.sh [--purge]       # user-level install; LINKONE_SKIP_SYSTEMD=1 for sandbox/fake-HOME tests
linkone status | pair | devices | revoke <id> | qr | doctor | cert | macro init|list|check | mirror test|forget
```

Gotchas: delete `__pycache__` after mutation tests (same-size edits in the same second can leave a stale .pyc). `systemd --user` and a real `/dev/uinput` are not available in the cloud sandbox: say what only my PC/phone can verify.

## Testing standard

Unit tests, contract tests (the web key names are checked against the server; the keymap against `/usr/include/linux/input-event-codes.h`), mutation checks for security-relevant code (prove the test fails when the check is removed), and headless-Chrome end-to-end with real touch events against a real server plus the engine in `--dry-run`. `python tools/e2e/e2e.py` runs the real server (TLS) + engine in `--dry-run` through a protocol client and headless Chrome with real touch events (45 checks incl. screen mirror gestures in both styles with the GStreamer test pattern, uses a temp dir, touches nothing real); `tools/e2e/latency.py` prints the loopback latency floor. Run both before a release.

## State of the project

Units 1 to 12 are built and tested (engine, server + pairing, trackpad, keyboard, CLI/packaging, HTTPS with a local CA, media keys, lock/suspend/power with hold, unpair, macro deck, system monitor, screen mirror with phone-style touch and a touchpad-style switch, touch lock, large and full screen). Confirmed on my phone/PC through Unit 12's mirror. Not yet verified on real hardware: macro `launch` under systemd, mirror capture under the systemd service, multi-monitor mirror (absolute coordinates span the whole desktop). Latency numbers over real Wi-Fi are still to be recorded in `LATENCY.md`.

Known limits: HTTPS uses a user-installed local CA (Unit 7); Unicode typing uses the GTK/IBus Ctrl+Shift+U trick (best effort); the WebSocket Origin allowlist is computed at start-up, so restart the server after an IP change; mirror is JPEG (about 13-16 Mbit/s at 1024 px on a busy desktop), H.264 would cut that about five times but x264 is GPL; one mirror viewer at a time; mirror assumes a single monitor.

## Roadmap (suggested order)

1. (done in code) HTTPS with a local name-constrained CA, not mkcert.
2. (done, Unit 8) media keys + lock/suspend/poweroff. 3. (done, Unit 10) macro deck. 4. (done, Unit 11) live system monitor. 5. Local voice commands (Whisper.cpp + small local model, confirmation before acting).
6. (done, Unit 12, confirmed working on my phone) screen mirror with phone-style touch (tap, swipe, long-press; touchpad style switchable), lock, large, full screen (button swaps the trackpad for the live desktop; taps map to absolute coordinates). Needs: an absolute-pointer virtual device and protocol message in the engine, a binary video channel plus UI toggle, capture through the GNOME screen-share portal (permission prompt on the PC). Do HTTPS first; a screen stream is sensitive. Build capture as a separate on-demand component.

## How I want you to work

- I am learning: explain the mechanism behind each decision. Work unit by unit: discuss design first, wait for my go-ahead, build in small tested steps, end with experiments I can run myself.
- Ask only when the decision is mine; otherwise decide and say so. Never claim it works unless you ran it; list what is unverified.
- Remind me when to commit, push and tag (tag v0.9.0 after Unit 9 checks; nothing pushed to origin yet, no git credentials in the sandbox).
- Keep dependencies few and licences clean; I may publish this as open source (licence not chosen yet; check my internship IP terms first).

## Related work in other places (context only)

This project was designed in a claude.ai chat session ("linkONE session") that holds the design history. Other systems that should integrate with linkONE are built as SEPARATE units that depend on linkONE one way only, use only its documented interfaces (control socket JSON lines, `docs/protocol.md`), and request changes through a written LINKONE CHANGE REQUEST instead of editing linkONE internals. If a task here would break that boundary, say so and ask me first.
