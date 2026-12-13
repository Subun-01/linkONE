// DOM glue for the Power panel. Logic lives in system.js.
import { Hold, SYSTEM_BUTTONS, resultMessage } from './system.js';

export class SysPanel {
  constructor(link, els) {
    this.link = link;
    this.els = els;
    this.active = null;       // { hold, button, raf }
    for (const spec of SYSTEM_BUTTONS) this._build(spec);
    els.toggle.addEventListener('click', () => {
      const open = els.panel.hidden;
      els.panel.hidden = !open;
      els.toggle.classList.toggle('on', open);
      if (!open) this.cancel();
    });
  }

  _build(spec) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = spec.hold ? 'hold' : '';
    b.innerHTML = '<span class="fill"></span><span class="lbl"></span>';
    b.querySelector('.lbl').textContent = spec.hold ? `${spec.label} (hold)` : spec.label;
    this.els.panel.querySelector('.syskeys').appendChild(b);

    if (!spec.hold) {
      b.addEventListener('click', () => this.link.sendSystem(spec.action));
      return;
    }
    b.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      if (this.active) return;
      b.setPointerCapture(e.pointerId);
      const hold = new Hold();
      hold.start(performance.now());
      this.link.sendSystemArm(spec.action);     // the server starts its own clock now
      this.active = { hold, button: b, raf: 0 };
      this._note(`Keep holding ${spec.label.toLowerCase()}...`);
      const tick = () => {
        const a = this.active;
        if (!a || a.hold !== hold) return;
        const now = performance.now();
        b.style.setProperty('--p', hold.progress(now).toFixed(3));
        if (hold.done(now)) {
          this.active = null;
          b.style.setProperty('--p', 0);
          if (navigator.vibrate) navigator.vibrate(60);
          this.link.sendSystem(spec.action);
          return;
        }
        a.raf = requestAnimationFrame(tick);
      };
      this.active.raf = requestAnimationFrame(tick);
    });
    const release = () => { if (this.active && this.active.button === b) { this.cancel(); this._note('Cancelled.'); } };
    for (const t of ['pointerup', 'pointercancel', 'lostpointercapture']) b.addEventListener(t, release);
  }

  // Released early, page hidden, panel closed, connection lost: nothing stays armed.
  cancel() {
    const a = this.active;
    if (!a) return;
    cancelAnimationFrame(a.raf);
    a.button.style.setProperty('--p', 0);
    a.hold.cancel();
    this.active = null;
    this.link.sendSystemCancel();
  }

  onResult(msg) { this._note(resultMessage(msg)); }
  _note(text) { this.els.note.textContent = text; }
}
