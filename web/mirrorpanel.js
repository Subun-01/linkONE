// DOM glue for screen mirror + touch-screen mode. Logic lives in touchscreen.js.
//
// Frames arrive as binary messages (0x10 + JPEG). createImageBitmap decodes off the main thread;
// while one frame decodes, newer ones replace the pending slot, so the picture is always the
// latest and decoding never queues up (same "latest wins" rule as on the server).
import { TouchScreen, mirrorMessage } from './touchscreen.js';

export class MirrorPanel {
  constructor(link, els) {
    this.link = link;
    this.els = els;                     // { toggle, wrap, canvas, note, hideWhenOn: [elements] }
    this.on = false;
    this.locked = false;
    this.ctx = els.canvas.getContext('2d');
    this.style = this._loadStyle();
    this.ts = new TouchScreen(this.style);
    this.ticker = 0;
    this.decoding = false;
    this.pending = null;
    this.frames = 0;
    this.bytes = 0;
    els.toggle.addEventListener('click', () => this.set(!this.on));
    els.close.addEventListener('click', () => this.set(false));
    els.mode.addEventListener('click', () => this.setStyle(this.style === 'screen' ? 'pad' : 'screen'));
    this._paintStyle();
    els.lock.addEventListener('click', () => this.setLocked(!this.locked));
    els.large.addEventListener('click', () => this.setLarge(!els.wrap.classList.contains('large')));
    els.full.addEventListener('click', () => this.toggleFullscreen());
    document.addEventListener('fullscreenchange', () => this._fullscreenChanged());
    this._bindTouch();
    setInterval(() => this._rate(), 1000);
  }

  // Touch style: 'screen' = like a phone (tap clicks, swipe scrolls), 'pad' = like a touchpad
  // (finger points, double tap clicks). Remembered on the phone.
  _loadStyle() {
    try { return localStorage.getItem('linkone.mirrorStyle') === 'pad' ? 'pad' : 'screen'; } catch { return 'screen'; }
  }

  setStyle(style) {
    this._send(this.ts.cancel());                     // never switch mid-drag with a button held
    this.style = style;
    this.ts = new TouchScreen(style);
    try { localStorage.setItem('linkone.mirrorStyle', style); } catch { /* storage blocked: not remembered */ }
    this._paintStyle();
  }

  _paintStyle() {
    this.els.mode.textContent = this.style === 'screen' ? 'Touch: screen' : 'Touch: pad';
    this.els.mode.title = this.style === 'screen'
      ? 'Like a phone: tap clicks, swipe scrolls, long press right-clicks. Tap to switch to touchpad style.'
      : 'Like a touchpad: finger points, double tap clicks. Tap to switch to phone style.';
  }

  // Touch lock: the picture keeps updating but fingers are ignored, so a resting palm or a
  // pocketed phone cannot click anything on the PC. The buttons below the picture still work.
  setLocked(locked) {
    this.locked = locked;
    this._send(this.ts.cancel());                     // a drag in progress must let go of the button
    this.els.lock.textContent = locked ? 'Unlock touch' : 'Lock touch';
    this.els.lock.classList.toggle('on', locked);
    this.els.wrap.classList.toggle('locked', locked);
  }

  setLarge(large) {
    this.els.wrap.classList.toggle('large', large);
    this.els.large.classList.toggle('on', large);
    this.els.large.textContent = large ? 'Smaller' : 'Large';
  }

  async toggleFullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else {
        await this.els.wrap.requestFullscreen({ navigationUI: 'hide' });
        // A landscape phone shows a 16:9 desktop much bigger. Best effort: not every browser allows it.
        try { await screen.orientation.lock('landscape'); } catch { /* not supported or refused */ }
      }
    } catch {
      this.els.note.textContent = 'Full screen is not available in this browser.';
    }
  }

  _fullscreenChanged() {
    const full = document.fullscreenElement === this.els.wrap;
    this.els.wrap.classList.toggle('fullscreen', full);
    this.els.full.textContent = full ? 'Exit full screen' : 'Full screen';
    this.els.full.classList.toggle('on', full);
    if (!full) { try { screen.orientation.unlock(); } catch { /* ignore */ } }
  }

  set(on) {
    if (!on && document.fullscreenElement) document.exitFullscreen().catch(() => {});
    if (!on) this.setLocked(false);                   // the next session starts unlocked
    this.on = on;
    this.els.wrap.hidden = !on;
    for (const el of this.els.hideWhenOn) el.hidden = on;
    this.els.toggle.classList.toggle('on', on);
    this._send(this.ts.cancel());
    this.els.note.textContent = on ? 'Starting...' : '';
    this.sync();
  }

  // Toggle, page visibility and reconnects all come through here.
  sync() { this.link.mirror(this.on && !document.hidden); }

  onState(msg) {
    if (!this.on) return;
    if (msg.state === 'off') {
      if (!msg.error) return;              // the server confirming our own "off"
      this.set(false);                     // denied, busy, crashed...: back to the trackpad
    }
    this.els.note.textContent = mirrorMessage(msg);   // the note stays visible after set(false)
  }

  onFrame(buf) {
    if (!this.on) return;
    this.frames++;
    this.bytes += buf.byteLength;
    this.pending = buf;
    if (!this.decoding) this._decode();
  }

  async _decode() {
    this.decoding = true;
    while (this.pending) {
      const buf = this.pending;
      this.pending = null;
      try {
        const bmp = await createImageBitmap(new Blob([new Uint8Array(buf, 1)], { type: 'image/jpeg' }));
        const c = this.els.canvas;
        if (c.width !== bmp.width || c.height !== bmp.height) { c.width = bmp.width; c.height = bmp.height; }
        this.ctx.drawImage(bmp, 0, 0);
        bmp.close();
      } catch { /* a corrupt frame is skipped */ }
    }
    this.decoding = false;
  }

  _rate() {
    if (this.on && this.frames) this.els.note.textContent = `${this.frames} fps, ${Math.round(this.bytes / 1024)} KB/s`;
    this.frames = 0;
    this.bytes = 0;
  }

  _bindTouch() {
    const c = this.els.canvas;
    // The canvas is laid out with its picture's exact aspect ratio, so the touch position inside
    // its box IS the position on the PC screen, as a fraction.
    const point = (t) => {
      const r = c.getBoundingClientRect();
      return { id: t.identifier, x: t.clientX, y: t.clientY, fx: (t.clientX - r.left) / r.width, fy: (t.clientY - r.top) / r.height };
    };
    const handle = (kind) => (e) => {
      e.preventDefault();
      if (this.locked) return;                        // touch lock: swallow the touch, do nothing
      const now = performance.now();
      for (const t of e.changedTouches) this._send(this.ts[kind](point(t), now));
      if (e.touches.length > 0) this._startTicker(); else this._stopTicker();
    };
    c.addEventListener('touchstart', handle('down'), { passive: false });
    c.addEventListener('touchmove', handle('move'), { passive: false });
    c.addEventListener('touchend', handle('up'), { passive: false });
    c.addEventListener('touchcancel', (e) => { e.preventDefault(); this._send(this.ts.cancel()); }, { passive: false });
  }

  // Long-press detection needs time to pass while the finger is perfectly still: no event fires
  // then, so poll while any finger is down (screen style) and buzz once when the press registers.
  _startTicker() {
    if (this.ticker || this.style !== 'screen') return;
    this.ticker = setInterval(() => this._send(this.ts.tick(performance.now())), 50);
  }

  _stopTicker() {
    clearInterval(this.ticker);
    this.ticker = 0;
  }

  cancel() { this._stopTicker(); this._send(this.ts.cancel()); }

  _send(actions) {
    for (const a of actions) {
      if (a.abs) this.link.sendAbs(a.abs[0], a.abs[1], this.ts.mode !== 'drag' && this.ts.mode !== 'swipe');   // clicks never drop their position
      else if (a.button !== undefined) this.link.sendButton(a.button, a.down);
      else if (a.scroll) this.link.sendScroll(a.scroll[0], a.scroll[1]);
      else if (a.haptic && navigator.vibrate) navigator.vibrate(40);   // long press registered
    }
  }
}
