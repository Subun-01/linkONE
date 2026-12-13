// DOM glue for the Power panel. Logic lives in system.js, the hold gesture in holdbutton.js.
import { bindHold, holdButton } from './holdbutton.js';
import { SYSTEM_BUTTONS, resultMessage } from './system.js';

export class SysPanel {
  constructor(link, els) {
    this.link = link;
    this.els = els;
    this.holds = [];
    for (const spec of SYSTEM_BUTTONS) this._build(spec);
    els.toggle.addEventListener('click', () => {
      const open = els.panel.hidden;
      els.panel.hidden = !open;
      els.toggle.classList.toggle('on', open);
      if (!open) this.cancel();
    });
  }

  _build(spec) {
    const b = holdButton(spec.label, spec.hold);
    this.els.panel.querySelector('.syskeys').appendChild(b);
    if (!spec.hold) {
      b.addEventListener('click', () => this.link.sendSystem(spec.action));
      return;
    }
    this.holds.push(bindHold(b, {
      arm: () => { this.link.sendSystemArm(spec.action); this._note(`Keep holding ${spec.label.toLowerCase()}...`); },
      fire: () => this.link.sendSystem(spec.action),
      cancel: () => { this.link.sendSystemCancel(); this._note('Cancelled.'); },
    }));
  }

  // Page hidden, panel closed, connection lost: nothing stays armed.
  cancel() { for (const h of this.holds) h.cancel(); }

  onResult(msg) { this._note(resultMessage(msg)); }
  _note(text) { this.els.note.textContent = text; }
}
