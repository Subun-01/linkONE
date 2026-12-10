# phone-remote protocol (v1)

Two links, two protocols. This file is the source of truth; `engine/protocol.h` and
`server/phone_remote/protocol.py` must both match it.

```
phone (PWA) --[A: WebSocket]--> Python server --[B: Unix socket]--> C++ engine
```

## B. Server to engine (Unix domain socket, SOCK_SEQPACKET)

Socket: `$XDG_RUNTIME_DIR/phone-remote/engine.sock`, mode 0600, same-uid only.
One `send()` is one message; byte 0 is the type; multi-byte fields are little-endian.

| Type | Id | Layout (struct format) | Bytes |
|---|---|---|---|
| MOVE | 0x01 | `<Bhh` dx, dy | 5 |
| BUTTON | 0x02 | `<BBB` button (0 left, 1 right, 2 middle), down (0/1) | 3 |
| SCROLL | 0x03 | `<Bhh` vertical, horizontal | 5 |
| KEY | 0x04 | `<BHB` Linux keycode, down (0/1) | 4 |
| RELEASE_ALL | 0x05 | `<B` | 1 |

The engine drops the connection on any malformed message and releases every held
key when a client disconnects.

## A. Phone to server (WebSocket, port 8765)

Plain `ws://` on the LAN in v1 (HTTPS is a later upgrade). Compression is disabled to
avoid latency. Two frame kinds share one connection.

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

### Input (hot path)

Binary frames with exactly the layouts of table B (types 0x01 to 0x05). The server
validates, clamps (`|dx|,|dy| <= 1000`, `|scroll| <= 20`, keycodes 1 to 255) and
forwards. The phone never talks to the engine directly.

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
