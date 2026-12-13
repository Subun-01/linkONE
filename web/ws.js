// Connection to the linkONE server: authentication, reconnect, binary input frames, RTT.
// Wire format: docs/protocol.md

const TOKEN_KEY = 'linkone.token';
const MSG_MOVE = 1, MSG_BUTTON = 2, MSG_SCROLL = 3, MSG_ABS = 6, MSG_FRAME = 0x10;
const MAX_BUFFERED = 8192;  // bytes; above this the link is congested, so drop cursor moves

export class Link {
  // events: { state(name, detail), rtt(ms) }
  //   state names: needs-pairing | connecting | ready | reconnecting | locked | error
  constructor(events) {
    this.ev = events;
    this.ws = null;
    this.ready = false;
    this.token = safeGet(TOKEN_KEY);
    this.retry = 0.5;
    this.timer = null;
    this.pingTimer = null;
    this.pings = new Map();
    this.pingN = 0;
    this.pairRequest = null;
    this.sentFrames = 0;
  }

  start() {
    if (this.token) this._connect();
    else this.ev.state('needs-pairing');
  }

  // First-time setup: PIN shown on the PC.
  pair(pin, name) {
    this.pairRequest = { pin, name };
    this._connect();
  }

  forget() {
    safeSet(TOKEN_KEY, null);
    this.token = null;
  }

  _connect() {
    clearTimeout(this.timer);
    if (this.ws && this.ws.readyState <= WebSocket.OPEN) return;
    this.ev.state(this.retry > 0.5 ? 'reconnecting' : 'connecting');
    const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}`);
    ws.binaryType = 'arraybuffer';
    this.ws = ws;
    ws.onopen = () => {
      if (this.pairRequest) ws.send(JSON.stringify({ t: 'pair', ...this.pairRequest }));
      else ws.send(JSON.stringify({ t: 'auth', token: this.token }));
    };
    ws.onmessage = (e) => this._onMessage(e);
    ws.onclose = (e) => this._onClose(e);
    ws.onerror = () => {};  // onclose always follows
  }

  _onMessage(e) {
    if (typeof e.data !== 'string') {
      // The only binary message the server sends: a mirror frame (0x10 + JPEG).
      if (e.data instanceof ArrayBuffer && e.data.byteLength > 1 && new Uint8Array(e.data, 0, 1)[0] === MSG_FRAME && this.ev.frame) this.ev.frame(e.data);
      return;
    }
    let msg;
    try { msg = JSON.parse(e.data); } catch { return; }
    if (msg.t === 'paired') {
      this.token = msg.token;
      safeSet(TOKEN_KEY, msg.token);
      this.pairRequest = null;
    } else if (msg.t === 'ready') {
      this.ready = true;
      this.retry = 0.5;
      this.ev.state('ready');
      this._startPings();
    } else if (msg.t === 'pong') {
      const t0 = this.pings.get(msg.n);
      if (t0 !== undefined) {
        this.pings.delete(msg.n);
        this.ev.rtt(performance.now() - t0, msg.engine);
      }
    } else if (msg.t === 'unpaired') {
      this.unpaired = true;
    } else if (msg.t === 'mirror_state') {
      if (this.ev.mirrorState) this.ev.mirrorState(msg);
    } else if (msg.t === 'stats') {
      if (this.ev.stats) this.ev.stats(msg);
    } else if (msg.t === 'macros') {
      if (this.ev.macros) this.ev.macros(msg);
    } else if (msg.t === 'macro_result') {
      if (this.ev.macroResult) this.ev.macroResult(msg);
    } else if (msg.t === 'system_result') {
      if (this.ev.system) this.ev.system(msg);
    } else if (msg.t === 'error') {
      this.lastError = msg.code;
    }
  }

  _onClose(e) {
    this.ready = false;
    clearInterval(this.pingTimer);
    this.pings.clear();
    const code = e.code;
    if (code === 4001) {
      if (this.pairRequest) {
        this.ev.state('needs-pairing', this.lastError || 'bad_pin');  // wrong PIN: try again
        this.pairRequest = null;
      } else if (this.unpaired) {
        this.unpaired = false;
        this.forget();                                               // we asked for it
        this.ev.state('needs-pairing', 'unpaired');
      } else {
        this.forget();                                               // token revoked or unknown
        this.ev.state('needs-pairing', 'bad_token');
      }
      return;
    }
    if (code === 4004) {
      this.ev.state('locked');
      this.timer = setTimeout(() => this._connect(), 30000);
      return;
    }
    if (code === 4002 || code === 4003) this.ev.state('error', this.lastError);
    this.timer = setTimeout(() => this._connect(), this.retry * 1000);
    this.retry = Math.min(this.retry * 2, 5);
  }

  _startPings() {
    clearInterval(this.pingTimer);
    const ping = () => {
      if (!this.ready) return;
      const n = ++this.pingN;
      this.pings.set(n, performance.now());
      if (this.pings.size > 10) this.pings.delete(this.pings.keys().next().value);
      this.ws.send(JSON.stringify({ t: 'ping', n }));
    };
    ping();  // measure straight away so the overlay has a number within milliseconds
    this.pingTimer = setInterval(ping, 1000);
  }

  // The tab came back to the foreground (phones kill sockets while asleep).
  resume() {
    if (!this.ready && this.token && !this.pairRequest) {
      this.retry = 0.5;
      this._connect();
    }
  }

  _canSend() {
    return this.ready && this.ws.readyState === WebSocket.OPEN;
  }

  sendMove(dx, dy) {
    if (!this._canSend() || this.ws.bufferedAmount > MAX_BUFFERED) return;
    const b = new DataView(new ArrayBuffer(5));
    b.setUint8(0, MSG_MOVE);
    b.setInt16(1, dx, true);
    b.setInt16(3, dy, true);
    this.ws.send(b.buffer);
    this.sentFrames++;
  }

  sendScroll(v, h) {
    if (!this._canSend() || this.ws.bufferedAmount > MAX_BUFFERED) return;
    const b = new DataView(new ArrayBuffer(5));
    b.setUint8(0, MSG_SCROLL);
    b.setInt16(1, v, true);
    b.setInt16(3, h, true);
    this.ws.send(b.buffer);
    this.sentFrames++;
  }

  // Touch-screen mode: absolute position, x/y in 0..65535. Positions that precede a click are
  // never dropped (force); continuous drag positions may be, like cursor moves.
  sendAbs(x, y, force = false) {
    if (!this._canSend() || (!force && this.ws.bufferedAmount > MAX_BUFFERED)) return;
    const b = new DataView(new ArrayBuffer(5));
    b.setUint8(0, MSG_ABS);
    b.setUint16(1, x, true);
    b.setUint16(3, y, true);
    this.ws.send(b.buffer);
    this.sentFrames++;
  }

  // Screen mirror on/off: the server starts/stops the capture process.
  mirror(on) { this._sendJson({ t: 'mirror', on: !!on }); }

  // Never dropped: a lost button-up would leave a button stuck on the PC.
  sendButton(which, down) {
    if (!this._canSend()) return;
    this.ws.send(new Uint8Array([MSG_BUTTON, which, down ? 1 : 0]));
  }

  // Keyboard messages are JSON; the server owns the layout (docs/protocol.md).
  sendKey(name, mods = []) {
    if (this._canSend()) this.ws.send(JSON.stringify({ t: 'key', name, mods }));
  }

  sendText(s) {
    if (this._canSend() && s) this.ws.send(JSON.stringify({ t: 'text', s }));
  }

  // Power panel (docs/protocol.md). `system_arm` starts the server's hold clock.
  sendSystemArm(action) { this._sendJson({ t: 'system_arm', action }); }
  sendSystemCancel() { this._sendJson({ t: 'system_cancel' }); }
  sendSystem(action) { this._sendJson({ t: 'system', action }); }
  // Live system monitor: the server pushes `stats` once a second while on.
  monitor(on) { this._sendJson({ t: 'monitor', on: !!on }); }

  // Macro deck (docs/protocol.md): the phone only ever sends ids.
  requestMacros() { this._sendJson({ t: 'macros' }); }
  sendMacro(id) { this._sendJson({ t: 'macro', id }); }
  sendMacroArm(id) { this._sendJson({ t: 'macro_arm', id }); }
  sendMacroCancel() { this._sendJson({ t: 'macro_cancel' }); }
  _sendJson(obj) { if (this._canSend()) this.ws.send(JSON.stringify(obj)); }

  // Ask the PC to forget this phone. Only possible while connected: forgetting the token
  // locally without telling the PC would leave it valid there. Returns false if offline.
  unpair() {
    if (!this._canSend()) return false;
    this.ws.send(JSON.stringify({ t: 'unpair' }));
    return true;
  }

  sendReleaseAll() {
    if (this._canSend()) this.ws.send(JSON.stringify({ t: 'release_all' }));
  }
}

function safeGet(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}

function safeSet(key, value) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch { /* storage can be blocked; pairing will simply be repeated */ }
}
