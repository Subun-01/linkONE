// DOM glue for the Macros panel. The deck is fetched from the PC each time the panel opens.
import { bindHold, holdButton } from './holdbutton.js';
import { deckMessage, macroResultMessage, sanitizeItems } from './macros.js';

export class MacroPanel {
  constructor(link, els) {
    this.link = link;
    this.els = els;
    this.holds = [];
    this.labels = new Map();
    els.toggle.addEventListener('click', () => {
      const open = els.panel.hidden;
      els.panel.hidden = !open;
      els.toggle.classList.toggle('on', open);
      if (open) { this._note('Loading...'); this.link.requestMacros(); } else this.cancel();
    });
  }

  onDeck(msg) {
    this.cancel();
    this.holds = [];
    this.labels.clear();
    const grid = this.els.panel.querySelector('.macrokeys');
    grid.replaceChildren();
    for (const m of sanitizeItems(msg.items)) {
      this.labels.set(m.id, m.label);
      const b = holdButton(m.label, m.confirm);   // textContent only: labels are never parsed as HTML
      b.dataset.id = m.id;
      grid.appendChild(b);
      if (!m.confirm) {
        b.addEventListener('click', () => this.link.sendMacro(m.id));
        continue;
      }
      this.holds.push(bindHold(b, {
        arm: () => { this.link.sendMacroArm(m.id); this._note(`Keep holding "${m.label}"...`); },
        fire: () => this.link.sendMacro(m.id),
        cancel: () => { this.link.sendMacroCancel(); this._note('Cancelled.'); },
      }, m.holdMs));
    }
    this._note(deckMessage(msg));
  }

  onResult(msg) { this._note(macroResultMessage(msg, this.labels.get(msg.id))); }
  cancel() { for (const h of this.holds) h.cancel(); }
  _note(text) { this.els.note.textContent = text; }
}
