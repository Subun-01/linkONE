// Pure gesture logic: no DOM, no network. Feed it touch snapshots, it calls handlers.
// Keeping this free of browser APIs means it can be unit-tested with plain Node.
//
// Mapping:
//   one-finger drag            move the cursor
//   one-finger tap             left click
//   two-finger tap             right click
//   two-finger drag            scroll
//   tap, then touch and drag   hold the left button and drag (select text, move windows)

const NEVER = -Infinity;  // 'no previous tap': a plain 0 would look like a tap at time zero

const DEFAULTS = {
  tapMs: 250,         // a touch shorter than this, with little movement, is a tap
  tapSlop: 10,        // px a finger may wander and still count as a tap
  doubleTapMs: 300,   // second touch within this arms tap-and-drag
  twoFingerTapMs: 300,
  twoFingerSlop: 14,
};

export class Gestures {
  // handlers: { move(dx, dy), scroll(dx, dy), button(which, down) } with which 0=left 1=right 2=middle
  constructor(handlers, options = {}) {
    this.h = handlers;
    this.o = { ...DEFAULTS, ...options };
    this.reset();
    this.lastTapEnd = NEVER;
  }

  reset() {
    this.mode = 'idle';            // idle | one | drag | two | ignore
    this.last = new Map();         // touch id -> last {x, y}
    this.origin = null;            // where the gesture began
    this.startTime = 0;
    this.moved = false;
    this.armDrag = false;
    this.pending = { x: 0, y: 0 };  // movement held back until we know it is not a tap
    this.invalid = false;          // 3+ fingers: never a tap
    this.twoTapDone = false;
  }

  touchStart(touches, now) {
    if (this.mode === 'idle' && touches.length === 1) {
      this.mode = 'one';
      this.startTime = now;
      this.moved = false;
      this.origin = { ...touches[0] };
      this.armDrag = now - this.lastTapEnd <= this.o.doubleTapMs;
      this.pending = { x: 0, y: 0 };
      this.invalid = false;
    } else if (touches.length >= 2) {
      if (this.mode === 'drag') this.h.button(0, false);  // a second finger cancels a drag
      if (this.mode !== 'two') {
        this.mode = 'two';
        this.startTime = now;
        this.moved = false;
        this.armDrag = false;
        this.pending = { x: 0, y: 0 };
        this.twoTapDone = false;
        this.origin = centroid(touches);
      }
      if (touches.length >= 3) this.invalid = true;
    }
    this._remember(touches);
  }

  touchMove(touches, now) {
    if (this.mode === 'one' || this.mode === 'drag') {
      const t = touches[0];
      const prev = this.last.get(t.id);
      if (!prev) return this._remember(touches);
      const dx = t.x - prev.x;
      const dy = t.y - prev.y;
      this._remember(touches);

      if (!this.moved) {
        this.pending.x += dx;
        this.pending.y += dy;
        if (Math.hypot(t.x - this.origin.x, t.y - this.origin.y) <= this.o.tapSlop) return;
        this.moved = true;
        if (this.armDrag) {
          this.mode = 'drag';
          this.armDrag = false;
          this.h.button(0, true);
        }
        this.h.move(this.pending.x, this.pending.y);  // release the held-back movement
        this.pending = { x: 0, y: 0 };
        return;
      }
      this.h.move(dx, dy);
    } else if (this.mode === 'two') {
      const before = centroidOfLast(this.last, touches);
      const after = centroid(touches);
      this._remember(touches);
      if (!before) return;
      const dx = after.x - before.x;
      const dy = after.y - before.y;
      if (!this.moved) {
        this.pending.x += dx;
        this.pending.y += dy;
        if (Math.hypot(after.x - this.origin.x, after.y - this.origin.y) <= this.o.twoFingerSlop) return;
        this.moved = true;
        this.h.scroll(this.pending.x, this.pending.y);
        this.pending = { x: 0, y: 0 };
        return;
      }
      this.h.scroll(dx, dy);
    }
  }

  // `touches` is the list of fingers still down AFTER this event.
  touchEnd(touches, now) {
    if (this.mode === 'drag') {
      if (touches.length === 0) {
        this.h.button(0, false);
        this.lastTapEnd = NEVER;
        this.reset();
      }
      return;
    }

    if (this.mode === 'one' && touches.length === 0) {
      const wasTap = !this.moved && now - this.startTime <= this.o.tapMs;
      if (wasTap) {
        this.h.button(0, true);
        this.h.button(0, false);
      }
      // A tap that was itself the second half of a double tap must not arm a third.
      this.lastTapEnd = wasTap && !this.armDrag ? now : NEVER;
      this.reset();
      return;
    }

    if (this.mode === 'two') {
      if (!this.twoTapDone && !this.moved && !this.invalid && now - this.startTime <= this.o.twoFingerTapMs) {
        this.twoTapDone = true;
        this.h.button(1, true);
        this.h.button(1, false);
      }
      this.lastTapEnd = NEVER;
      if (touches.length === 0) {
        this.reset();
      } else {
        this.mode = 'ignore';  // one finger left over from a two-finger gesture: do nothing
        this._remember(touches);
      }
      return;
    }

    if (touches.length === 0) this.reset();
  }

  // Touch was interrupted (incoming call, system gesture). Never leave a button held.
  cancel() {
    if (this.mode === 'drag') this.h.button(0, false);
    this.lastTapEnd = NEVER;
    this.reset();
  }

  _remember(touches) {
    this.last = new Map(touches.map((t) => [t.id, { x: t.x, y: t.y }]));
  }
}

function centroid(touches) {
  const n = touches.length;
  return {
    x: touches.reduce((s, t) => s + t.x, 0) / n,
    y: touches.reduce((s, t) => s + t.y, 0) / n,
  };
}

// Centroid of where the *same* fingers were at the previous event.
function centroidOfLast(last, touches) {
  const prev = touches.map((t) => last.get(t.id)).filter(Boolean);
  if (prev.length !== touches.length || prev.length === 0) return null;
  return centroid(prev);
}

// Collects fractional movement and flushes whole units once per animation frame, carrying
// the remainder over so slow drags are never lost to rounding.
export class Batcher {
  constructor() {
    this.sensitivity = 1.5;     // cursor pixels per finger pixel
    this.naturalScroll = true;  // content follows the fingers, like a phone
    this.scrollStepPx = 40;     // finger pixels per wheel notch
    this.maxDelta = 1000;       // matches the server clamp (docs/protocol.md)
    this.mx = 0; this.my = 0; this.sv = 0; this.sh = 0;
  }

  addMove(dx, dy) {
    this.mx += dx * this.sensitivity;
    this.my += dy * this.sensitivity;
  }

  addScroll(dx, dy) {
    const s = this.naturalScroll ? 1 : -1;
    this.sv += (s * dy) / this.scrollStepPx;     // fingers up -> content up -> wheel down (negative)
    this.sh += (-s * dx) / this.scrollStepPx;    // fingers left -> content left -> wheel right (positive)
  }

  // sink: { move(dx, dy), scroll(v, h) } receives whole numbers only.
  flush(sink) {
    const ix = clamp(Math.trunc(this.mx), this.maxDelta);
    const iy = clamp(Math.trunc(this.my), this.maxDelta);
    if (ix !== 0 || iy !== 0) {
      sink.move(ix, iy);
      this.mx -= ix;
      this.my -= iy;
    }
    const iv = clamp(Math.trunc(this.sv), 20);
    const ih = clamp(Math.trunc(this.sh), 20);
    if (iv !== 0 || ih !== 0) {
      sink.scroll(iv, ih);
      this.sv -= iv;
      this.sh -= ih;
    }
  }

  clear() {
    this.mx = this.my = this.sv = this.sh = 0;
  }
}

function clamp(v, limit) {
  return Math.max(-limit, Math.min(limit, v));
}
