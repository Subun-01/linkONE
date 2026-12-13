# linkONE: project context for Claude Code

linkONE is an offline-first remote control for my Ubuntu 26 PC (GNOME, Wayland) from my Android phone over home Wi-Fi: trackpad, keyboard, and later more. Version 0.7.0. Owner: Soumitra (fresher CS engineer, targeting embedded / edge AI / ML-systems roles; this repo is also a portfolio project).

## Architecture (read this before changing anything)

```
phone (Chrome PWA, vanilla JS) --WebSocket :8765--> server (Python asyncio, POLICY)
                                   --Unix SOCK_SEQPACKET--> engine (C++17, MECHANISM, /dev/uinput)
`linkone` CLI --Unix control.sock--> server
```

- `engine/` C++ daemon `linkone-engined`: the only process that opens `/dev/uinput`. Single-threaded `poll()`, `SO_PEERCRED` same-uid check, bitset of held keys, `release_all()` on ANY client disconnect. `--dry-run` prints `EV type= code= value=` instead of touching the kernel. Wire structs in `engine/protocol.h` (static_assert'ed sizes).
- `server/linkONE/` Python package: `ws_server.py` (WebSocket handler, rate limit, held-input tracking, session registry), `protocol.py` (validate/clamp/re-encode binary frames), `keymap.py` (US-QWERTY, server owns the layout), `auth.py` (PIN pairing, hashed tokens, lockout, revoke), `engine_client.py` (non-blocking SEQPACKET client, droppable moves vs queued key/button messages), `static.py` (serves `web/` with strict CSP), `system_actions.py` (lock/suspend/poweroff: fixed commands, server-timed 2.5 s hold, cooldown), `tls.py` (local name-constrained CA + server cert via the openssl CLI; `linkone cert`), `control.py` + `cli.py` (local management channel and `linkone` command), `paths.py`, `net.py`, `mdns.py`.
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
.venv/bin/python -m pytest server                # ~145 tests (auth, protocol, keymap vs kernel header, control socket, CLI, ...)
(cd web && node --test tests/*.test.mjs)         # 47 tests; Node 22 needs the explicit glob
./install.sh   /  ./uninstall.sh [--purge]       # user-level install; LINKONE_SKIP_SYSTEMD=1 for sandbox/fake-HOME tests
linkone status | pair | devices | revoke <id> | qr | doctor
```

Gotchas: delete `__pycache__` after mutation tests (same-size edits in the same second can leave a stale .pyc). `systemd --user` and a real `/dev/uinput` are not available in the cloud sandbox: say what only my PC/phone can verify.

## Testing standard

Unit tests, contract tests (the web key names are checked against the server; the keymap against `/usr/include/linux/input-event-codes.h`), mutation checks for security-relevant code (prove the test fails when the check is removed), and headless-Chrome end-to-end with real touch events against a real server plus the engine in `--dry-run`. The browser e2e scripts were written as scratch files and are not yet in the repo: moving them to `tools/e2e/` is a good next cleanup.

## State of the project

Done and confirmed on my phone: Units 1 to 5 (engine, server + pairing, trackpad, keyboard). Unit 6 (CLI, packaging, docs, keyboard-refocus fix) is delivered; real-device verification pending: keyboard no longer pops back after Back, reboot-and-login with no terminal, `linkone revoke` kicking a live phone, latency numbers for `LATENCY.md`.

Known limits: HTTPS is implemented (Unit 7, real-phone CA install unverified); Unicode typing uses the GTK/IBus Ctrl+Shift+U trick (best effort); a dropped key-up after an engine-backlog overflow can stay down until `linkone-engine` restarts; no Origin check on the WebSocket (token auth makes cross-site use fail, but an allowlist is a cheap extra layer).

## Roadmap (suggested order)

1. (done in code) HTTPS with a local name-constrained CA, not mkcert.
2. (Unit 8, code done) media/volume keys via the key path, lock/suspend/poweroff via fixed loginctl/systemctl commands with a hold; real-phone and real-PC verification pending. 3. Whitelisted macro deck. 4. Live system monitor from /proc and /sys. 5. Local voice commands (Whisper.cpp + small local model, confirmation before acting).
6. Idea under discussion: screen mirror with touch-screen mode (button swaps the trackpad for the live desktop; taps map to absolute coordinates). Needs: an absolute-pointer virtual device and protocol message in the engine, a binary video channel plus UI toggle, capture through the GNOME screen-share portal (permission prompt on the PC). Do HTTPS first; a screen stream is sensitive. Build capture as a separate on-demand component.

## How I want you to work

- I am learning: explain the mechanism behind each decision. Work unit by unit: discuss design first, wait for my go-ahead, build in small tested steps, end with experiments I can run myself.
- Ask only when the decision is mine; otherwise decide and say so. Never claim it works unless you ran it; list what is unverified.
- Remind me when to commit, push and tag (v0.7.0 tagged locally, not pushed; Unit 6 device checks still tracked above).
- Keep dependencies few and licences clean; I may publish this as open source (licence not chosen yet; check my internship IP terms first).

## Related work in other places (context only)

This project was designed in a claude.ai chat session ("linkONE session") that holds the design history. Other systems that should integrate with linkONE are built as SEPARATE units that depend on linkONE one way only, use only its documented interfaces (control socket JSON lines, `docs/protocol.md`), and request changes through a written LINKONE CHANGE REQUEST instead of editing linkONE internals. If a task here would break that boundary, say so and ask me first.
