// DOM glue: turns browser touch events into Gestures input and flushes once per frame.
import { Batcher, Gestures } from './gestures.js';

export class Trackpad {
  constructor(padEl, link) {
    this.pad = padEl;
    this.link = link;
    this.batcher = new Batcher();
    this.gestures = new Gestures({
      move: (dx, dy) => this.batcher.addMove(dx, dy),
      scroll: (dx, dy) => this.batcher.addScroll(dx, dy),
      button: (which, down) => {
        this._flush();  // keep order: queued motion goes out before a click or drag starts
        this.link.sendButton(which, down);
        if (down && navigator.vibrate) navigator.vibrate(8);
      },
    });
    this.sink = {
      move: (dx, dy) => this.link.sendMove(dx, dy),
      scroll: (v, h) => this.link.sendScroll(v, h),
    };
    this.running = false;
    this._bind();
  }

  setSensitivity(value) { this.batcher.sensitivity = value; }
  setNaturalScroll(on) { this.batcher.naturalScroll = on; }

  start() {
    if (this.running) return;
    this.running = true;
    const tick = () => {
      if (!this.running) return;
      this._flush();
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  stop() {
    this.running = false;
    this.cancel();
  }

  // Drop everything in flight and make sure nothing stays pressed on the PC.
  cancel() {
    this.gestures.cancel();
    this.batcher.clear();
    this.link.sendReleaseAll();
  }

  _flush() {
    this.batcher.flush(this.sink);
  }

  _bind() {
    const snapshot = (list) => Array.from(list, (t) => ({ id: t.identifier, x: t.clientX, y: t.clientY }));
    const opts = { passive: false };  // we must be able to preventDefault to stop scrolling/zoom

    this.pad.addEventListener('touchstart', (e) => {
      e.preventDefault();
      this.gestures.touchStart(snapshot(e.touches), performance.now());
    }, opts);
    this.pad.addEventListener('touchmove', (e) => {
      e.preventDefault();
      this.gestures.touchMove(snapshot(e.touches), performance.now());
    }, opts);
    this.pad.addEventListener('touchend', (e) => {
      e.preventDefault();
      this.gestures.touchEnd(snapshot(e.touches), performance.now());
    }, opts);
    this.pad.addEventListener('touchcancel', (e) => {
      e.preventDefault();
      this.gestures.cancel();
    }, opts);

    // Mouse fallback so the page can be tried from a desktop browser too.
    let mouseDown = false;
    const mouse = (e) => [{ id: -1, x: e.clientX, y: e.clientY }];
    this.pad.addEventListener('mousedown', (e) => {
      mouseDown = true;
      this.gestures.touchStart(mouse(e), performance.now());
    });
    window.addEventListener('mousemove', (e) => {
      if (mouseDown) this.gestures.touchMove(mouse(e), performance.now());
    });
    window.addEventListener('mouseup', (e) => {
      if (!mouseDown) return;
      mouseDown = false;
      this.gestures.touchEnd([], performance.now());
    });
  }
}
