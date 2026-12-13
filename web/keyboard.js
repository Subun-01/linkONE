// Pure keyboard logic: no DOM, no network. Tested with plain Node.
//
// The phone sends meaning, not keycodes: {name, mods} for a key tap and plain strings for
// text. The server owns the layout. See docs/protocol.md.

const MOD_ORDER = ['ctrl', 'alt', 'shift', 'super'];

// --- sticky modifiers ---------------------------------------------------------------------
// Tap once: applies to the next key only ("once"). Tap twice quickly: stays on until tapped
// again ("locked"). A phone has no way to hold a key while pressing another, so we latch.
export class Modifiers {
  constructor(doubleTapMs = 400) {
    this.doubleTapMs = doubleTapMs;
    this.state = { ctrl: 'off', alt: 'off', shift: 'off', super: 'off' };
    this.armedAt = {};
  }

  tap(name, now) {
    const s = this.state[name];
    if (s === 'off') {
      this.state[name] = 'once';
      this.armedAt[name] = now;
    } else if (s === 'once' && now - this.armedAt[name] <= this.doubleTapMs) {
      this.state[name] = 'locked';
    } else {
      this.state[name] = 'off';
    }
  }

  active() {
    return MOD_ORDER.filter((m) => this.state[m] !== 'off');
  }

  // Modifiers to apply to the key being sent now. One-shot ones are used up; locked stay.
  consume() {
    const mods = this.active();
    for (const m of mods) if (this.state[m] === 'once') this.state[m] = 'off';
    return mods;
  }

  clear() {
    for (const m of MOD_ORDER) this.state[m] = 'off';
  }
}

// --- soft-keyboard text -------------------------------------------------------------------
// Phone keyboards edit a text box, so we mirror the box onto the PC. Compare the box before
// and after each edit: erase what disappeared, type what appeared. Autocorrect and
// predictive text then behave correctly (they are just an erase plus a retype).
// Counting is by code point, so one emoji is one backspace, as on the PC.
export function diffText(prev, cur) {
  const a = Array.from(prev);
  const b = Array.from(cur);
  let i = 0;
  while (i < a.length && i < b.length && a[i] === b[i]) i++;
  return { backspaces: a.length - i, text: b.slice(i).join('') };
}

// Split into pieces of at most `max` code points (the server accepts 500 per message).
export function chunkText(text, max = 400) {
  const chars = Array.from(text);
  const out = [];
  for (let i = 0; i < chars.length; i += max) out.push(chars.slice(i, i + max).join(''));
  return out;
}

// --- physical keys pressed while the text box has focus --------------------------------------
const NAV = {
  ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down',
  Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown',
  Escape: 'esc', Tab: 'tab', Insert: 'insert',
};
const ASCII_PRINTABLE = /^[\x20-\x7e]$/;

// Which keydown events are forwarded as key taps. Ordinary typing is NOT forwarded here: it
// arrives through the `input` event, which is the only path that works for phone keyboards.
// Backspace and Delete are forwarded only when the box is empty (nothing local to edit).
export function mapKeyEvent(e, { empty }) {
  if (e.isComposing) return null;
  const hasCmd = e.ctrlKey || e.altKey || e.metaKey;
  const mods = [];
  if (e.ctrlKey) mods.push('ctrl');
  if (e.altKey) mods.push('alt');
  if (e.shiftKey) mods.push('shift');
  if (e.metaKey) mods.push('super');

  let name = null;
  if (NAV[e.key]) name = NAV[e.key];
  else if (/^F([1-9]|1[0-2])$/.test(e.key)) name = e.key.toLowerCase();
  else if (e.key === 'Backspace' || e.key === 'Delete') {
    if (!empty) return null;
    name = e.key.toLowerCase();
  } else if (e.key === 'Enter') {
    if (!hasCmd) return null;
    name = 'enter';
  } else if (hasCmd && ASCII_PRINTABLE.test(e.key)) name = e.key;
  else return null;
  return { name, mods };
}

// --- on-screen key layout -----------------------------------------------------------------
const mod = (name, label) => ({ kind: 'mod', name, label });
const key = (name, label, repeat = false) => ({ kind: 'key', name, label, repeat });
// Media keys: no modifiers, and volume repeats slower than arrow keys so the level is tunable.
const media = (name, label, interval = 0) => ({ kind: 'media', name, label, repeat: interval > 0, interval });

export const KEY_ROWS = [
  [mod('ctrl', 'Ctrl'), mod('alt', 'Alt'), mod('shift', 'Shift'), mod('super', 'Super'), key('esc', 'Esc'), key('tab', 'Tab')],
  [key('left', '◀', true), key('up', '▲', true), key('down', '▼', true), key('right', '▶', true), key('home', 'Home'), key('end', 'End')],
  [key('backspace', '⌫', true), key('delete', 'Del', true), key('enter', 'Enter', true), key('pageup', 'PgUp', true), key('pagedown', 'PgDn', true), key('insert', 'Ins')],
];

export const MEDIA_KEYS = [
  media('previous', '⏮'), media('playpause', '⏯'), media('next', '⏭'),
  media('volumedown', 'Vol −', 120), media('mute', 'Mute'), media('volumeup', 'Vol +', 120),
];

export const MORE_KEYS = [
  ...Array.from({ length: 12 }, (_, i) => key(`f${i + 1}`, `F${i + 1}`)),
  key('capslock', 'Caps'),
  key('space', 'Space', true),
];

// Every key name and modifier name the UI can send, so a test can prove the server accepts
// all of them. Modifiers travel in `mods`, never as a key name.
const ALL_BUTTONS = [...KEY_ROWS.flat(), ...MORE_KEYS, ...MEDIA_KEYS];
export function allKeyNames() {
  return [...new Set(ALL_BUTTONS.filter((k) => k.kind === 'key' || k.kind === 'media').map((k) => k.name))];
}
export function allModNames() {
  return [...new Set(ALL_BUTTONS.filter((k) => k.kind === 'mod').map((k) => k.name))];
}

export const REPEAT_DELAY_MS = 400;
export const REPEAT_INTERVAL_MS = 40;
