# linkONE threat model

linkONE lets a phone type and click on your PC. That is a powerful capability (whoever can
inject keystrokes can run code as you), so the security story matters more than the UI.

## What we protect

The ability to create keyboard and mouse input on the PC, and the secrets that grant it
(PIN, phone tokens).

## Who might attack

| Attacker | Example | Can they get in? |
|---|---|---|
| Another device on the same Wi-Fi | guest, roommate, compromised IoT gadget | Not without the one-time PIN or a stolen token. 10 failures per IP in 60 s locks that IP out. |
| Someone guessing the PIN | scripted attempts | 6 digits, 5-minute life, single use, burned after 5 wrong tries (across all clients). |
| Someone sniffing Wi-Fi traffic | open or shared network | **Yes, this is the main accepted risk (see below).** |
| A malicious local program | something else running as you | It can already do anything you can; the control socket does not widen that. |
| A different local user | another account on the PC | No: sockets are 0600 in a 0700 directory, plus a kernel-checked uid test. |
| A stolen / lost phone | | Revoke it: `linkone revoke <id>` (disconnects it immediately). |

## Controls that exist today

- **No root.** The engine and server are ordinary user services. The only root step is
  installing a udev rule that grants *your login session* access to `/dev/uinput`.
- **Pairing PIN**: 6 digits from `secrets`, 5-minute life, single use, compared in constant time.
- **Tokens**: 256-bit random; only the SHA-256 hash is stored (`devices.json`, mode 0600,
  directory 0700, written atomically). A leaked `devices.json` does not leak usable tokens.
- **Per-IP lockout** and a **token-bucket rate limit** (300 msg/s) per connection.
- **Strict input validation** on every frame: deltas clamped, key codes range-checked, key
  names resolved server-side from a fixed table (the phone sends meaning, never raw codes),
  frames capped at 4096 bytes, text capped at 500 characters.
- **Fail-safe input**: anything a phone is holding (keys, buttons) is released when it
  disconnects for any reason, and the engine releases everything if the server dies.
- **Local-only management**: `linkone` talks to the server over a Unix socket (never a port),
  protected by file modes and `SO_PEERCRED`.
- **Revocation** takes effect immediately, including for a phone that is connected right now.
- **Sandboxing options** in the systemd units that work for user services (no new privileges,
  address-family filter, W^X for the engine, ...).
- **Web hardening**: strict CSP (`script-src 'self'`), path traversal blocked, allowlisted file types.

## Transport: HTTPS / WSS with a local CA

The page and the WebSocket are served over TLS (1.2+). `linkone cert` (or the first server start)
creates a local CA and a server certificate with the `openssl` CLI.

- The CA is **name-constrained** to `linkone.local`, `localhost` and private-range IPs, so a
  leaked `ca.key` cannot mint a certificate for a public site, even if `ca.crt` is trusted by a phone.
- `ca.key` stays on the PC (`~/.config/linkone/tls/`, dir 0700, files 0600) because the server
  needs it to re-issue the server certificate when the PC's IP changes. Anyone who can read your
  home directory as you can already control your PC, so this adds no new local exposure.
- Only `ca.crt` goes to the phone. Verify its fingerprint on the phone; do not fetch it over the network.
- Installing a CA on Android lets that CA vouch for the names it is constrained to. Remove it
  (Settings -> Security -> Credentials -> User) if you stop using linkONE.
- **Origin allowlist.** Browsers attach the page's origin to every WebSocket handshake and
  a malicious web page cannot forge it. The server accepts only its own addresses
  (`https://<LAN IP | linkone.local | localhost>:<port>`) and refuses all others with 403 before
  authentication. Clients that send no Origin (CLI tools) are not browsers, so cross-site
  attacks do not apply and they still need a token. The list is computed at start-up; if the PC
  gets a new IP, restart the server (the certificate needs re-issuing anyway).
- The CSP only allows `wss:`, and there is no HTTP listener, so there is no downgrade path.
  `--insecure-http` is a dev flag that logs a warning; never use it on a shared network.
- Not covered: a malicious process running as you (it can read the CA key), and an attacker who
  convinces you to install a different CA (hence the fingerprint check).
- Pair with a PIN only while you are looking at the PC; the PIN window closes after one use.
- If in doubt: `linkone revoke` and re-pair.

## System actions (lock, suspend, power off)

A paired phone can lock, suspend or power off the PC. This is deliberate and limited:
- The phone names an action from a fixed list; the commands are constants run without a shell,
  so there is nothing to inject into.
- Suspend and power off require a hold that the **server** times (2.5 s minimum between
  `system_arm` and `system` on the same connection). A buggy client, a stray replayed message
  or a second phone cannot trigger them. Arms are single-use and expire.
- Cooldowns stop repeated triggering; every action is logged with the device name.
- Not covered: a stolen but still-paired phone can do all of this. Use `linkone revoke`.
- A phone can unpair itself (`{"t":"unpair"}`): the token hash is deleted before the reply, so the
  token is dead even if the phone keeps a copy. A phone cannot unpair any other device.

## Macro deck

A macro can launch a program, so `macros.json` is as sensitive as your shell rc files.
- The phone sends only an id; it never sees or supplies keys, text, programs or arguments.
- The file must be owned by you and not group/world-writable, else the whole deck is disabled
  (fail closed). Any invalid entry disables the whole file, so a typo never half-loads.
- `launch` is an argument list run without a shell; the program is resolved to an absolute path
  at load time. There is no `shell` macro type on purpose.
- `confirm: true` macros need the server-timed hold (`hold_ms`, set on the PC, 1 to 10 s); every
  run is logged with the device name.

## System monitor

Read-only numbers from `/proc` and `/sys` (CPU, memory, temperature, battery, network totals,
disk, load, uptime), only to authenticated phones and only while subscribed. No process list,
no file names, no per-connection network data.

## Screen mirror

The most sensitive feature: it shows everything on your screen.
- **GNOME is the gatekeeper.** Capture goes through the ScreenCast portal: the first time, GNOME's
  own dialog asks you to choose a screen and allow it; while capturing, GNOME shows its
  screen-sharing indicator in the top bar. linkONE cannot hide either.
- The permission is remembered with a portal restore token (`~/.config/linkone/mirror.token`,
  0600). `linkone mirror forget` deletes it; GNOME also lets you revoke it.
- The capture runs only on demand, for one authenticated phone, over TLS, and stops on
  disconnect, unpair, or when the phone turns it off or is hidden (page in the background).
- The capture is a separate process (system python3 + GStreamer); the network-facing server
  never loads a media framework, and the capture process has no network access of its own.
- Frames are never written to disk or logged.
- Not covered: someone who can see the phone's screen sees your PC screen.

## Not covered

- A compromised phone or a compromised PC account.
- Denial of service by someone physically able to jam the Wi-Fi.
- Shoulder-surfing the PIN during the 5-minute window.
