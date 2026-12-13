// Wires the link, trackpad and UI together.
import { Link } from './ws.js';
import { Trackpad } from './trackpad.js';
import { KeyPanel } from './keypanel.js';
import { SysPanel } from './syspanel.js';
import { MacroPanel } from './macropanel.js';
import { MonitorPanel } from './monitorpanel.js';
import { MirrorPanel } from './mirrorpanel.js';

const $ = (id) => document.getElementById(id);
const store = {
  get(key, fallback) {
    try { const v = localStorage.getItem(key); return v === null ? fallback : JSON.parse(v); } catch { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* ignore */ }
  },
};

const STATUS_TEXT = {
  connecting: 'Connecting...',
  reconnecting: 'Reconnecting...',
  ready: 'Connected',
  locked: 'Too many attempts. Retrying in 30 s',
  error: 'Connection error',
};
const PAIR_ERRORS = {
  bad_pin: 'Wrong PIN. Check the PC and try again.',
  no_pairing_window: 'No PIN is active. On the PC run:  linkone pair',
  bad_token: 'This phone is no longer paired. Enter a new PIN.',
  unpaired: 'This phone was unpaired. To pair again, run  linkone pair  on the PC.',
};

const rtts = [];
let framesAtLastTick = 0;
let fps = 0;

const link = new Link({
  state(name, detail) {
    const needsPairing = name === 'needs-pairing';
    $('pair-screen').hidden = !needsPairing;
    $('pad-screen').hidden = needsPairing;
    $('status').dataset.state = name;
    $('status-text').textContent = STATUS_TEXT[name] || '';
    $('pair-error').textContent = needsPairing && detail ? (PAIR_ERRORS[detail] || 'Pairing failed.') : '';
    if (name === 'ready') { pad.start(); requestWakeLock(); stats.sync(); mirror.sync(); } else { pad.stop(); }
  },
  system(msg) { power.onResult(msg); },
  macros(msg) { deck.onDeck(msg); },
  stats(msg) { stats.onStats(msg); },
  frame(buf) { mirror.onFrame(buf); },
  mirrorState(msg) { mirror.onState(msg); },
  macroResult(msg) { deck.onResult(msg); },
  rtt(ms, engineUp) {
    rtts.push(ms);
    if (rtts.length > 60) rtts.shift();
    // The phone can be connected while the PC-side input engine is down; say so instead of
    // letting the trackpad silently do nothing.
    const status = $('status');
    if (engineUp === false && status.dataset.state === 'ready') {
      status.dataset.state = 'error';
      $('status-text').textContent = 'Connected, but the PC input engine is offline';
    } else if (engineUp !== false && status.dataset.state === 'error' && link.ready) {
      status.dataset.state = 'ready';
      $('status-text').textContent = STATUS_TEXT.ready;
    }
  },
});

const pad = new Trackpad($('pad'), link);
const keys = new KeyPanel(link, {
  panel: $('keys'), toggle: $('keys-toggle'), box: $('typebox'), live: $('live'), send: $('send-text'),
  grid: $('keygrid'), more: $('morekeys'), moreToggle: $('more-toggle'),
  media: $('media'), mediaToggle: $('media-toggle'),
});

const power = new SysPanel(link, { panel: $('power'), toggle: $('power-toggle'), note: $('power-note') });
const mirror = new MirrorPanel(link, {
  toggle: $('mirror-toggle'), wrap: $('screenwrap'), canvas: $('screen'), note: $('mirror-note'),
  mode: $('touch-mode'), lock: $('touch-lock'), large: $('screen-large'), full: $('screen-full'), close: $('screen-close'),
  hideWhenOn: [$('pad'), $('buttons')],
});
const stats = new MonitorPanel(link, { panel: $('monitor'), toggle: $('monitor-toggle'), list: $('monitor-list') });
const deck = new MacroPanel(link, { panel: $('macros'), toggle: $('macros-toggle'), note: $('macros-note') });

// --- unpair: the PC forgets this phone; a new PIN is needed to come back ------------------
$('unpair').addEventListener('click', () => {
  if (!link.ready) { $('status-text').textContent = 'Connect first, then unpair.'; return; }
  if (window.confirm('Unpair this phone? The PC will forget it and you will need a new PIN.')) link.unpair();
});

// --- pairing form -----------------------------------------------------------------
$('pair-form').addEventListener('submit', (e) => {
  e.preventDefault();
  const pin = $('pin').value.trim();
  if (!/^\d{6}$/.test(pin)) { $('pair-error').textContent = 'Enter the 6-digit PIN.'; return; }
  $('pair-error').textContent = '';
  link.pair(pin, $('device-name').value.trim() || 'Phone');
});
$('device-name').value = store.get('linkone.name', 'My phone');
$('device-name').addEventListener('change', () => store.set('linkone.name', $('device-name').value));

// --- settings ---------------------------------------------------------------------
const sens = $('sens');
sens.value = store.get('linkone.sens', 1.5);
const applySens = () => { pad.setSensitivity(Number(sens.value)); $('sens-value').textContent = Number(sens.value).toFixed(1); };
sens.addEventListener('input', () => { applySens(); store.set('linkone.sens', Number(sens.value)); });
applySens();

const natural = $('natural');
natural.checked = store.get('linkone.natural', true);
natural.addEventListener('change', () => { pad.setNaturalScroll(natural.checked); store.set('linkone.natural', natural.checked); });
pad.setNaturalScroll(natural.checked);

// --- mouse buttons: press and hold, so dragging with the buttons works ------------------
for (const el of document.querySelectorAll('[data-button]')) {
  const which = Number(el.dataset.button);
  let down = false;
  const press = (e) => { e.preventDefault(); if (down) return; down = true; el.setPointerCapture(e.pointerId); el.classList.add('down'); link.sendButton(which, true); };
  const release = () => { if (!down) return; down = false; el.classList.remove('down'); link.sendButton(which, false); };
  el.addEventListener('pointerdown', press);
  el.addEventListener('pointerup', release);
  el.addEventListener('pointercancel', release);
  el.addEventListener('lostpointercapture', release);
}

// --- latency overlay (tap the status bar to show or hide) ---------------------------------
$('status').addEventListener('click', () => { $('stats').hidden = !$('stats').hidden; });
setInterval(() => {
  fps = link.sentFrames - framesAtLastTick;
  framesAtLastTick = link.sentFrames;
  if (rtts.length === 0) { $('stats').textContent = 'RTT: waiting...'; return; }
  const sorted = [...rtts].sort((a, b) => a - b);
  const median = sorted[Math.floor(sorted.length / 2)];
  const p95 = sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))];
  $('stats').textContent = `RTT median ${median.toFixed(0)} ms, p95 ${p95.toFixed(0)} ms, ${fps} frames/s`;
}, 1000);

// --- phone lifecycle ----------------------------------------------------------------
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { pad.cancel(); keys.reset(); power.cancel(); deck.cancel(); mirror.cancel(); }
  else link.resume();
  stats.sync();
  mirror.sync();
});
window.addEventListener('blur', () => pad.cancel());
window.addEventListener('pagehide', () => { pad.cancel(); power.cancel(); deck.cancel(); });

// Keep the screen awake while connected. Chrome only offers this on HTTPS, so on plain
// http it is simply unavailable and the phone may sleep (see docs).
let wakeLock = null;
async function requestWakeLock() {
  if (!('wakeLock' in navigator) || wakeLock) return;
  try {
    wakeLock = await navigator.wakeLock.request('screen');
    wakeLock.addEventListener('release', () => { wakeLock = null; });
  } catch { /* denied or unsupported */ }
}
$('wake-note').hidden = 'wakeLock' in navigator;

link.start();
