// DOM glue for the keyboard panel: key buttons, sticky modifiers, live typing.
import {
  KEY_ROWS, MEDIA_KEYS, MORE_KEYS, Modifiers, REPEAT_DELAY_MS, REPEAT_INTERVAL_MS, chunkText, diffText, mapKeyEvent,
} from './keyboard.js';

const MAX_LOCAL_CHARS = 200;  // the text box is a mirror; keep it short

export class KeyPanel {
  constructor(link, els) {
    this.link = link;
    this.els = els;
    this.mods = new Modifiers();
    this.modButtons = new Map();
    this.prev = '';
    this.live = true;
    this._buildKeys(els.grid, KEY_ROWS.flat());
    this._buildKeys(els.more, MORE_KEYS);
    if (els.media) {
      this._buildKeys(els.media, MEDIA_KEYS);
      els.mediaToggle.addEventListener('click', () => {
        const open = els.media.hidden;
        els.media.hidden = !open;
        els.mediaToggle.classList.toggle('on', open);
      });
    }
    this._bindTextBox();
    els.toggle.addEventListener('click', () => this.toggle());
    this._bindFocusGuards();
    els.moreToggle.addEventListener('click', () => {
      els.more.hidden = !els.more.hidden;
      els.moreToggle.textContent = els.more.hidden ? 'More keys' : 'Fewer keys';
    });
  }

  toggle() {
    const open = this.els.panel.hidden;
    this.els.panel.hidden = !open;
    this.els.toggle.classList.toggle('on', open);
    if (open) this.els.box.focus();  // focusing inside the tap opens the phone keyboard
    else { this.els.box.blur(); this.mods.clear(); this._paintMods(); }
  }

  // The trackpad calls preventDefault on touches, which also suppresses the browser's normal
  // "tap elsewhere = blur". Without these guards the box stays focused after the phone keyboard
  // is dismissed with Back, and the next touch makes Android show the keyboard again.
  _bindFocusGuards() {
    const { box, panel, toggle } = this.els;
    // (a) Any touch outside the panel and its toggle button releases focus.
    document.addEventListener('pointerdown', (e) => {
      if (document.activeElement !== box) return;
      if (panel.contains(e.target) || toggle.contains(e.target)) return;
      box.blur();
    }, true);
    // (b) When the on-screen keyboard disappears (Back), the viewport grows: release focus too.
    const vv = window.visualViewport;
    const height = () => (vv ? vv.height : window.innerHeight);
    let last = height();
    const onResize = () => {
      const h = height();
      if (h - last > 120 && document.activeElement === box) box.blur();
      last = h;
    };
    (vv || window).addEventListener('resize', onResize);
  }

  // Called when the page is hidden or the connection drops: nothing stays armed.
  reset() {
    this.mods.clear();
    this._paintMods();
  }

  // --- key buttons ----------------------------------------------------------------------
  _buildKeys(container, keys) {
    for (const k of keys) {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = k.label;
      b.dataset.name = k.name;
      b.setAttribute('aria-label', k.name);
      if (k.kind === 'mod') {
        b.classList.add('mod');
        this.modButtons.set(k.name, b);
        b.addEventListener('pointerdown', (e) => {
          e.preventDefault();
          this.mods.tap(k.name, performance.now());
          this._paintMods();
        });
      } else {
        this._bindKey(b, k);
      }
      // Keep focus in the text box so the phone keyboard stays open while using these.
      b.addEventListener('mousedown', (e) => e.preventDefault());
      container.appendChild(b);
    }
  }

  _bindKey(button, k) {
    let delay = null;
    let timer = null;
    const stop = () => {
      clearTimeout(delay);
      clearInterval(timer);
      delay = timer = null;
      button.classList.remove('down');
    };
    const fire = () => this.link.sendKey(k.name, k.kind === 'media' ? [] : this.mods.consume()), paint = () => this._paintMods();
    button.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      button.setPointerCapture(e.pointerId);
      button.classList.add('down');
      fire();
      paint();
      if (k.repeat) {
        delay = setTimeout(() => { timer = setInterval(() => this.link.sendKey(k.name, k.kind === 'media' ? [] : this.mods.active()), k.interval || REPEAT_INTERVAL_MS); }, REPEAT_DELAY_MS);
      }
    });
    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) button.addEventListener(type, stop);
  }

  _paintMods() {
    for (const [name, b] of this.modButtons) {
      const s = this.mods.state[name];
      b.classList.toggle('armed', s === 'once');
      b.classList.toggle('locked', s === 'locked');
    }
  }

  // --- text box -------------------------------------------------------------------------
  _bindTextBox() {
    const { box, live, send } = this.els;

    // Switching mode starts from an empty box. In live mode the box only mirrors text already
    // typed on the PC, so keeping it would make Send type it a second time.
    live.addEventListener('change', () => {
      this.live = live.checked;
      send.hidden = this.live;
      box.value = '';
      this.prev = '';
      box.focus();
    });
    send.addEventListener('click', () => {
      for (const part of chunkText(box.value)) this.link.sendText(part);
      box.value = '';
      this.prev = '';
    });

    box.addEventListener('input', () => {
      if (!this.live) return;
      const { backspaces, text } = diffText(this.prev, box.value);
      this.prev = box.value;
      for (let i = 0; i < backspaces; i++) this.link.sendKey('backspace', []);
      if (text) this._typeText(text);
      if (text.includes('\n') || Array.from(box.value).length > MAX_LOCAL_CHARS) {
        box.value = '';
        this.prev = '';
      }
    });

    box.addEventListener('keydown', (e) => {
      if (!this.live) return;
      const mapped = mapKeyEvent(e, { empty: box.value === '' });
      if (!mapped) return;
      e.preventDefault();
      // Modifiers armed on screen join the physical ones, so Ctrl-tap then a physical key works.
      const mods = [...new Set([...mapped.mods, ...this.mods.consume()])];
      this.link.sendKey(mapped.name, mods);
      this._paintMods();
    });
  }

  // Armed modifiers apply to the first typed character (Ctrl then "c" is Ctrl+C); the rest
  // of the text goes out as plain text.
  _typeText(text) {
    const mods = this.mods.consume();
    this._paintMods();
    const chars = Array.from(text);
    if (mods.length && /^[\x20-\x7e]$/.test(chars[0])) {
      this.link.sendKey(chars[0], mods);
      chars.shift();
    }
    if (chars.length) this.link.sendText(chars.join(''));
  }
}
