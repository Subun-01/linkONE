// Pure logic for touch-screen mode (screen mirror): touches on the live picture become pointer
// actions. No DOM, no network: tested with plain Node.
//
// It behaves like a TOUCHPAD that happens to be absolute, so resting a finger never clicks:
//   one finger touch/move   the pointer follows the finger (no click)
//   double tap              left click at that spot
//   double tap, hold, drag  left button held down while the finger moves (drag / select)
//   two-finger tap          right click at the pointer
//   two-finger drag         scroll
//
// Input points: {id, x, y, fx, fy}: x/y are phone screen pixels (for distances), fx/fy the
// finger's position as a fraction (0..1) of the displayed PC picture.
// Output actions: {abs: [X, Y]} (0..65535), {button: 0|1, down: bool}, {scroll: [v, h]}.

export const ABS_MAX = 65535;
export const TAP_MS = 250;            // a touch shorter than this (and not moved) is a "tap"
export const DOUBLE_MS = 350;         // max gap between the two taps of a double tap
export const SLOP_PX = 10;            // finger jitter allowed before a touch counts as moving
export const DOUBLE_SLOP_PX = 40;     // the second tap must land this close to the first
export const SCROLL_STEP_PX = 30;     // two-finger travel per wheel notch

const clamp01 = (v) => Math.min(1, Math.max(0, v));
export function toAbs(fx, fy) {
  return [Math.round(clamp01(fx) * ABS_MAX), Math.round(clamp01(fy) * ABS_MAX)];
}
const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);

export class TouchScreen {
  constructor() {
    this.lastTap = null;              // {x, y, t} of the previous tap, for double-tap detection
    this.pos = [0.5, 0.5];            // last pointer position (fractions), for right-click
    this.mode = 'idle';
    this._gesture();
  }

  _gesture() {
    this.mode = 'idle';               // idle | point | second | drag | scroll | done
    this.pts = new Map();
    this.start = null;
    this.scroll = null;
    this.acc = [0, 0];
    this.last = null;
  }

  _at(p) {
    this.pos = [p.fx, p.fy];
    return { abs: toAbs(p.fx, p.fy) };
  }

  down(p, t) {
    this.pts.set(p.id, p);
    const out = [];
    if (this.pts.size === 1) {
      const isDouble = this.lastTap && t - this.lastTap.t <= DOUBLE_MS && dist(this.lastTap, p) <= DOUBLE_SLOP_PX;
      this.start = { ...p, t, moved: false };
      this.mode = isDouble ? 'second' : 'point';
      out.push(this._at(p));
    } else if (this.pts.size === 2) {
      if (this.mode === 'drag') out.push({ button: 0, down: false });
      this.mode = 'scroll';
      this.lastTap = null;
      this.acc = [0, 0];
      this.last = this._centroid();
      this.scroll = { t, travel: 0 };
    }
    return out;
  }

  move(p) {
    if (!this.pts.has(p.id)) return [];
    this.pts.set(p.id, p);
    switch (this.mode) {
      case 'point':
        if (dist(this.start, p) > SLOP_PX) this.start.moved = true;
        return [this._at(p)];
      case 'second':
        if (dist(this.start, p) > SLOP_PX) {                       // double tap + move = drag
          this.mode = 'drag';
          return [{ button: 0, down: true }, this._at(p)];
        }
        return [];
      case 'drag':
        return [this._at(p)];
      case 'scroll':
        return this._scroll();
      default:
        return [];
    }
  }

  up(p, t) {
    if (!this.pts.has(p.id)) return [];
    this.pts.delete(p.id);
    const out = [];
    switch (this.mode) {
      case 'point':
        this.lastTap = !this.start.moved && t - this.start.t <= TAP_MS ? { x: this.start.x, y: this.start.y, t } : null;
        break;
      case 'second':
        if (t - this.start.t <= TAP_MS) {                          // the second tap of a double tap: click
          out.push(this._at(this.start), { button: 0, down: true }, { button: 0, down: false });
        }
        this.lastTap = null;
        break;
      case 'drag':
        out.push(this._at(p), { button: 0, down: false });
        this.lastTap = null;
        break;
      case 'scroll':
        if (t - this.scroll.t <= TAP_MS && this.scroll.travel <= SLOP_PX) {   // quick two-finger tap
          out.push({ abs: toAbs(this.pos[0], this.pos[1]) }, { button: 1, down: true }, { button: 1, down: false });
        }
        this.mode = 'done';                                         // the remaining finger does nothing
        break;
      default:
        break;
    }
    if (this.pts.size === 0) this._gesture();
    return out;
  }

  // Touch cancelled (incoming call, page hidden, lock pressed): never leave a button down.
  cancel() {
    const out = this.mode === 'drag' ? [{ button: 0, down: false }] : [];
    this._gesture();
    this.lastTap = null;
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
    const dx = c[0] - this.last[0], dy = c[1] - this.last[1];
    this.scroll.travel += Math.hypot(dx, dy);
    this.acc[0] += dy;
    this.acc[1] += dx;
    this.last = c;
    const v = Math.trunc(this.acc[0] / SCROLL_STEP_PX);
    const h = Math.trunc(this.acc[1] / SCROLL_STEP_PX);
    if (!v && !h) return [];
    this.acc[0] -= v * SCROLL_STEP_PX;
    this.acc[1] -= h * SCROLL_STEP_PX;
    return [{ scroll: [v || 0, h ? -h : 0] }];                      // never -0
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
