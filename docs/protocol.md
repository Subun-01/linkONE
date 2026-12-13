# linkONE protocol (v1)

Two links, two protocols. This file is the source of truth; `engine/protocol.h` and
`server/linkONE/protocol.py` must both match it.

```
phone (PWA) --[A: WebSocket]--> Python server --[B: Unix socket]--> C++ engine
```

## B. Server to engine (Unix domain socket, SOCK_SEQPACKET)

Socket: `$XDG_RUNTIME_DIR/linkone/engine.sock`, mode 0600, same-uid only.
One `send()` is one message; byte 0 is the type; multi-byte fields are little-endian.

| Type | Id | Layout (struct format) | Bytes |
|---|---|---|---|
| MOVE | 0x01 | `<Bhh` dx, dy | 5 |
| BUTTON | 0x02 | `<BBB` button (0 left, 1 right, 2 middle), down (0/1) | 3 |
| SCROLL | 0x03 | `<Bhh` vertical, horizontal | 5 |
| KEY | 0x04 | `<BHB` Linux keycode, down (0/1) | 4 |
| RELEASE_ALL | 0x05 | `<B` | 1 |
| ABS | 0x06 | `<BHH` x, y as fractions of the whole desktop, 0..65535 | 5 |

The engine drops the connection on any malformed message and releases every held
key when a client disconnects.

## A. Phone to server (WebSocket, port 8765)

The page is served over HTTPS and the socket is `wss://` on the same port (TLS 1.2+, server
certificate signed by the local CA, see `linkone cert`). Frames and messages are unchanged by TLS;
`--insecure-http` exists for development only. Compression is disabled to
avoid latency. Two frame kinds share one connection. A browser handshake must carry an `Origin`
that is one of the server's own addresses, otherwise it gets HTTP 403 (clients without an `Origin`
header are allowed and must still authenticate).

### Authentication (first message, within 5 seconds)

Text frame, JSON. The server accepts nothing else until this succeeds.

| Phone sends | Server replies on success |
|---|---|
| `{"t":"auth","token":"<token>"}` | `{"t":"ready"}` |
| `{"t":"pair","pin":"123456","name":"Pixel 7"}` | `{"t":"paired","token":"<token>"}` then `{"t":"ready"}` |

The phone stores the token (localStorage) and uses `auth` from then on.

Pairing rules:
- A PIN exists only while a pairing window is open: at server start when no device is
  paired, via `--pair`, or on `SIGUSR1`. It is 6 random digits, valid for 5 minutes.
- A PIN is single-use and is burned after 5 wrong attempts in total.
- Tokens are 256 bits of randomness; the server stores only their SHA-256 hash.
- More than 10 failures from one IP within 60 seconds locks that IP out for the window.

### Control (after ready)

Text frames, JSON:

| Phone sends | Server replies |
|---|---|
| `{"t":"ping","n":42}` | `{"t":"pong","n":42}` |
| `{"t":"release_all"}` | nothing |
| `{"t":"key","name":"c","mods":["ctrl"]}` | nothing (a key tap, see below) |
| `{"t":"text","s":"Hello, wörld!"}` | nothing (types the text, see below) |
| `{"t":"unpair"}` | `{"t":"unpaired"}`, then the server deletes this device's token and closes every session of it with 4001 `unpaired` / `revoked` |
| `{"t":"mirror","on":true}` | `{"t":"mirror_state","state":"starting"}`, then `waiting` (GNOME dialog shown), `streaming` (+ `width`, `height`), and binary frames (below); or `{"t":"mirror_state","state":"off","error":"..."}` |
| `{"t":"monitor","on":true}` | `{"t":"stats",...}` once per second until `{"t":"monitor","on":false}` or disconnect |
| `{"t":"macros"}` | `{"t":"macros","items":[{"id":"term","label":"Terminal","confirm":false}]}` (plus `"error":"bad_config"` if the PC's file is invalid) |
| `{"t":"macro","id":"term"}` | `{"t":"macro_result","id":"term","ok":true}` or `...,"ok":false,"error":"..."}` |
| `{"t":"macro_arm","id":"close"}` / `{"t":"macro_cancel"}` | nothing (hold-to-confirm, as for system actions) |
| `{"t":"system_arm","action":"suspend"}` | nothing (starts the hold clock, see below) |
| `{"t":"system_cancel"}` | nothing (clears every arm of this connection) |
| `{"t":"system","action":"lock"}` | `{"t":"system_result","action":"lock","ok":true}` or `...,"ok":false,"error":"..."}` |

### Screen mirror

`on` must be a JSON boolean. The server starts a separate capture process (`capture.py`, GNOME's
ScreenCast portal + GStreamer) only while a phone asks for it, for **one** phone at a time.
Frames are the only binary messages the server sends to the phone:

| Byte 0 | Rest | Meaning |
|---|---|---|
| `0x10` FRAME | a complete JPEG image (about 1024 px wide, quality 45, up to 15 per second) | the newest screen picture |

Frames are "latest wins" at both ends: if the phone or the network is slow, older frames are
skipped, never queued, so the picture never lags behind by more than a frame or two.
`mirror_state` errors: `busy` (another phone is mirroring), `unavailable` (no capture
interpreter), `denied` (declined on the PC), `timeout` (dialog not answered in 120 s),
`no_portal`, `missing_gstreamer`, `capture_failed`, `capture_ended`. The capture stops on
`{"t":"mirror","on":false}`, disconnect, unpair, or when the capture process exits.

Touch-screen mode sends `ABS` (0x06) positions computed from where the finger is on the picture,
plus the usual `BUTTON` and `SCROLL` frames. The phone has two gesture styles, both in
`web/touchscreen.js`; the protocol carries only their results:
- *screen* (default, like a phone): tap = left click, one-finger swipe = scroll, long press =
  right click, long press then drag = left button held, two-finger tap = right click.
- *pad* (like a touchpad): one finger = the pointer follows (no click), double tap = left click,
  double tap then hold and drag = left button held, two-finger tap = right click.
Two-finger drag scrolls in both.

### Monitor messages

`on` must be a JSON boolean (anything else closes the connection). A connection has at most one
feed; subscribing again replaces it. Each `stats` message (about 400 bytes):

```json
{"t":"stats","cpu":12.3,"cores":[10.0,14.5],"mem_used":4583059456,"mem_total":7471476736,
 "swap_used":0,"swap_total":4294963200,"load":[0.57,0.82,0.73],"temp_c":49.0,
 "battery":{"percent":100,"status":"Full"},"net_rx":174,"net_tx":326,
 "disk_used":72697716736,"disk_total":501809635328,"uptime":1296}
```

Sizes in bytes, rates in bytes/s, `uptime` in seconds. Any field can be `null` when the PC does
not have it (no battery, no sensor) or on the first sample (`cpu`, `net_*` need two samples).
No process information is ever sent.

### Macro messages

The deck lives on the PC (`~/.config/linkone/macros.json`, see `linkone macro init`). The phone
only ever receives `id`, `label`, `confirm` and only ever sends an `id`
(`^[a-z0-9][a-z0-9_-]{0,31}$`; anything else is a protocol error). Errors in `macro_result`:
`unknown_macro` (not in the current file), `not_armed` / `too_soon` / `expired` (a `confirm`
macro needs `macro_arm` at least `hold_ms` - 0.5 s, minimum 0.5 s, and at most 15 s before `macro`;
the listing carries `hold_ms` for confirm macros, default 1000, set per macro on the PC), `cooldown` (1 s per macro), `failed`
(a `launch` program could not be started). Macro arms are separate from system-action arms.

### System messages (lock, suspend, power off)

`action` is one of `lock`, `suspend`, `poweroff`. Anything else, a non-string, or `system_arm`
for `lock` is a protocol error (connection closed with `bad_message`). The phone never supplies
any part of a command: the server maps the action to a fixed command line (`loginctl lock-session`,
`systemctl suspend`, `systemctl poweroff`) and runs it without a shell.

- `lock` runs immediately.
- `suspend` and `poweroff` are accepted only after a hold: the phone sends `system_arm` when the
  finger goes down and `system` after 3 s. The server measures the time between the two itself
  and requires 2.5 s to 15 s. An arm belongs to one connection, is single-use, and is consumed
  by any attempt, accepted or not. `system_cancel` (finger lifted, page hidden) clears it.
- Refusals are non-fatal replies with `error`: `not_armed`, `too_soon`, `expired`, `cooldown`
  (2 s after lock, 10 s after suspend or poweroff, server-wide), `failed` (the command exited non-zero).
- Each accepted action is logged with the paired device's name.

### Keyboard messages

The phone never sends keycodes. The server owns the layout (US QWERTY) and does the mapping.

`key` taps one key with modifiers. The server presses the modifiers, then the key, then
releases in reverse order, in one uninterrupted step, so a modifier can never stay held.

- `name`: a single printable ASCII character (`"c"`, `"1"`, `";"`; an uppercase letter or
  a shifted symbol such as `"A"` or `"!"` adds Shift automatically), or one of `esc`,
  `tab`, `enter`, `space`, `backspace`, `delete`, `insert`, `home`, `end`, `pageup`,
  `pagedown`, `up`, `down`, `left`, `right`, `capslock`, `f1` to `f12`.
- `mods`: optional list of unique values from `ctrl`, `alt`, `shift`, `super`.
- Media keys: `playpause`, `next`, `previous`, `mute`, `volumeup`, `volumedown`. These take no
  modifiers (a non-empty `mods` is a protocol error and closes the connection).

`text` types a string, at most 500 characters per message.

- ASCII and `\n` (Enter) and `\t` (Tab) are typed as ordinary key presses.
- Any other character is entered with the GTK/IBus Unicode shortcut: Ctrl+Shift+U, the
  hex code point, Space. This is best effort: it works in GTK apps and in applications
  that use IBus, not in every program.
- Other control characters are skipped. The server paces key presses (about 2 ms per
  character) and stops typing if the connection closes.

Invalid `key` or `text` messages are a protocol violation (close code 4002).

### Input (hot path)

Binary frames with exactly the layouts of table B (types 0x01 to 0x06). The server
validates, clamps (`|dx|,|dy| <= 1000`, `|scroll| <= 20`, keycodes 1 to 255) and
forwards. The phone never talks to the engine directly.

`ABS` (touch-screen mode) puts the cursor at an absolute point: `x = 0` is the left edge of the
desktop and `65535` the right edge (same for `y`, top to bottom), so neither side needs to know
the PC's resolution. The engine moves a second virtual device, an absolute pointer like a VM's
"USB tablet"; clicks still use `BUTTON`. Like `MOVE`, it may be dropped under load (the newest
position wins).

### Errors and close codes

Errors are `{"t":"error","code":"<code>"}` followed by a close frame.

| Close code | Meaning | `code` values |
|---|---|---|
| 4001 | authentication failed | `bad_token`, `bad_pin`, `no_pairing_window` |
| 4002 | protocol violation | `bad_message`, `auth_timeout` |
| 4003 | rate limit exceeded (over 300 messages/s sustained) | `rate_limited` |
| 4004 | locked out | `locked_out` |

### Held-input safety

The server remembers which keys and buttons each phone connection is holding. When the
connection closes for any reason, the server sends the matching releases to the engine,
without disturbing input held by other connections.
