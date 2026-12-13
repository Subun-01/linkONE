// DOM glue for the Monitor panel. Subscribed only while the panel is open AND the page is visible,
// so a phone in a pocket costs the PC nothing.
import { rows } from './monitor.js';

export class MonitorPanel {
  constructor(link, els) {
    this.link = link;
    this.els = els;
    this.open = false;
    els.toggle.addEventListener('click', () => {
      this.open = els.panel.hidden;
      els.panel.hidden = !this.open;
      els.toggle.classList.toggle('on', this.open);
      if (this.open) els.list.textContent = 'Waiting for the PC...';
      this.sync();
    });
  }

  // Called on toggle, page visibility changes and reconnects.
  sync() { this.link.monitor(this.open && !document.hidden); }

  onStats(s) {
    if (!this.open) return;
    const list = this.els.list;
    list.replaceChildren();
    for (const [label, text, bar] of rows(s)) {
      const row = document.createElement('div');
      row.className = 'mrow';
      const l = document.createElement('span'); l.className = 'mlabel'; l.textContent = label;
      const v = document.createElement('span'); v.className = 'mvalue'; v.textContent = text;
      row.append(l, v);
      if (bar !== null && bar !== undefined) {
        const b = document.createElement('div'); b.className = 'mbar';
        b.style.setProperty('--w', `${bar.toFixed(1)}%`);
        row.append(b);
      }
      list.append(row);
    }
    if (Array.isArray(s.cores) && s.cores.length) {
      const cores = document.createElement('div');
      cores.className = 'mcores';
      for (const c of s.cores) {
        const cell = document.createElement('span');
        cell.style.setProperty('--h', `${Math.round(c ?? 0)}%`);
        cell.title = `${Math.round(c ?? 0)}%`;
        cores.append(cell);
      }
      list.append(cores);
    }
  }
}
