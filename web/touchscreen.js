// Pure logic for touch-screen mode (screen mirror): touches on the live picture become absolute
// pointer actions. No DOM, no network: tested with plain Node.
//
// Input points: {id, x, y, fx, fy}. x/y are screen pixels on the phone (for distance and slop),
// fx/fy are the finger's position as a fraction (0..1) of the displayed PC picture.
// Output actions: {abs: [X, Y]} (0..65535), {button: 0|1, down: bool}, {scroll: [v, h]}.

export const ABS_MAX = 65535;
export const LONG_PRESS_MS = 500;     // held this long without moving: right click
export const SLOP_PX = 10;            // finger jitter allowed before a touch becomes a drag
export const SCROLL_STEP_PX = 30;     // two-finger travel per wheel notch

const clamp01 = (v) => Math.min(1, Math.max(0, v));
export function toAbs(fx, fy) {
  return [Math.round(clamp01(fx) * ABS_MAX), Math.round(clamp01(fy) * ABS_MAX)];
}

export class TouchScreen {
  constructor() { this.reset(); }

  reset() {
    this.mode = 'idle';               // idle | pending | drag | scroll
    this.pts = new Map();
    this.start = null;
    this.acc = [0, 0];
    this.last = null;
  }

  down(p, t) {
    this.pts.set(p.id, p);
    const out = [];
    if (this.pts.size === 1) {
      this.mode = 'pending';
      this.start = { ...p, t };
    } else if (this.pts.size === 2) {
      if (this.mode === 'drag') out.push({ abs: toAbs(this.start.lastFx, this.start.lastFy) }, { button: 0, down: false });
      this.mode = 'scroll';
      this.acc = [0, 0];
      this.last = this._centroid();
    }
    return out;
  }

  move(p) {
    if (!this.pts.has(p.id)) return [];
    this.pts.set(p.id, p);
    if (this.mode === 'pending' && Math.hypot(p.x - this.start.x, p.y - this.start.y) > SLOP_PX) {
      this.mode = 'drag';
      this.start.lastFx = p.fx; this.start.lastFy = p.fy;
      return [{ abs: toAbs(this.start.fx, this.start.fy) }, { button: 0, down: true }, { abs: toAbs(p.fx, p.fy) }];
    }
    if (this.mode === 'drag') {
      this.start.lastFx = p.fx; this.start.lastFy = p.fy;
      return [{ abs: toAbs(p.fx, p.fy) }];
    }
    if (this.mode === 'scroll') return this._scroll();
    return [];
  }

  up(p, t) {
    if (!this.pts.has(p.id)) return [];
    this.pts.delete(p.id);
    const out = [];
    if (this.mode === 'pending') {
      const button = t - this.start.t >= LONG_PRESS_MS ? 1 : 0;   // long press = right click
      out.push({ abs: toAbs(this.start.fx, this.start.fy) }, { button, down: true }, { button, down: false });
    } else if (this.mode === 'drag') {
      out.push({ abs: toAbs(p.fx, p.fy) }, { button: 0, down: false });
    }
    if (this.pts.size === 0) this.reset();
    else if (this.mode !== 'scroll') this.mode = 'done';      // leftover finger after a tap/drag: ignore it
    return out;
  }

  // Touch cancelled (incoming call, page hidden): never leave a button down.
  cancel() {
    const out = this.mode === 'drag' ? [{ button: 0, down: false }] : [];
    this.reset();
    return out;
  }

  _centroid() {
    let x = 0, y = 0;
    for (const q of this.pts.values()) { x += q.x; y += q.y; }
    return [x / this.pts.size, y / this.pts.size];
  }

  // Natural scrolling, like any phone: fingers up = content up = wheel down.
  _scroll() {
    const c = this._centroid();
    this.acc[0] += c[1] - this.last[1];
    this.acc[1] += c[0] - this.last[0];
    this.last = c;
    const v = Math.trunc(this.acc[0] / SCROLL_STEP_PX);
    const h = Math.trunc(this.acc[1] / SCROLL_STEP_PX);
    if (!v && !h) return [];
    this.acc[0] -= v * SCROLL_STEP_PX;
    this.acc[1] -= h * SCROLL_STEP_PX;
    return [{ scroll: [v || 0, h ? -h : 0] }];   // never -0
  }
}

export const MIRROR_TEXT = {
  starting: 'Starting screen capture...',
  waiting: 'Allow screen sharing in the dialog on the PC.',
  streaming: '',
  off: 'Mirror off.',
  denied: 'Screen sharing was declined on the PC.',
  busy: 'Another phone is mirroring the screen.',
  unavailable: 'Screen capture is not available on the PC (needs python3-gi and GStreamer).',
  missing_gstreamer: 'GStreamer is missing a plugin on the PC (see: linkone doctor).',
  no_portal: 'The screen-sharing portal is not available on the PC.',
  timeout: 'Nobody answered the screen-sharing dialog on the PC.',
  capture_ended: 'Screen capture stopped.',
  capture_failed: 'Screen capture failed on the PC.',
};

export function mirrorMessage(msg) {
  if (msg.error) return MIRROR_TEXT[msg.error] || 'Screen capture stopped.';
  return MIRROR_TEXT[msg.state] ?? '';
}
