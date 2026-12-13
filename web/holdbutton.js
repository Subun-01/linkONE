// DOM glue: a "hold for 3 seconds" button, shared by the Power and Macros panels.
// The fill grows while held; lifting early (or calling cancel) aborts. The server times the hold
// independently, so this is a convenience for the human, not the security check.
import { Hold } from './system.js';

export function bindHold(button, { arm, fire, cancel }) {
  let hold = null;
  let raf = 0;
  const reset = () => {
    cancelAnimationFrame(raf);
    button.style.setProperty('--p', 0);
    hold = null;
  };
  const api = {
    get active() { return hold !== null; },
    cancel() {                       // released early, page hidden, panel closed
      if (!hold) return false;
      reset();
      cancel();
      return true;
    },
  };
  button.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    if (hold) return;
    button.setPointerCapture(e.pointerId);
    const h = new Hold();
    h.start(performance.now());
    hold = h;
    arm();                           // the server starts its own clock now
    const tick = () => {
      if (hold !== h) return;
      const now = performance.now();
      button.style.setProperty('--p', h.progress(now).toFixed(3));
      if (h.done(now)) {
        reset();
        if (navigator.vibrate) navigator.vibrate(60);
        fire();
        return;
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
  });
  for (const t of ['pointerup', 'pointercancel', 'lostpointercapture']) button.addEventListener(t, () => api.cancel());
  return api;
}

export function holdButton(label, hold) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = hold ? 'hold' : '';
  b.innerHTML = '<span class="fill"></span><span class="lbl"></span>';
  b.querySelector('.lbl').textContent = hold ? `${label} (hold)` : label;
  return b;
}
