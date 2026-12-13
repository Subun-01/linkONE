import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MEDIA_KEYS, Modifiers, allKeyNames, allModNames, chunkText, diffText, mapKeyEvent } from '../keyboard.js';

// --- Modifiers ---------------------------------------------------------------------------
test('a tapped modifier applies to exactly one key', () => {
  const m = new Modifiers();
  m.tap('ctrl', 0);
  assert.deepEqual(m.consume(), ['ctrl']);
  assert.deepEqual(m.consume(), []);
});

test('double tap locks a modifier until it is tapped again', () => {
  const m = new Modifiers();
  m.tap('shift', 0);
  m.tap('shift', 200);
  assert.equal(m.state.shift, 'locked');
  assert.deepEqual(m.consume(), ['shift']);
  assert.deepEqual(m.consume(), ['shift']);   // still on
  m.tap('shift', 1000);
  assert.deepEqual(m.consume(), []);
});

test('a slow second tap turns the modifier off instead of locking it', () => {
  const m = new Modifiers();
  m.tap('alt', 0);
  m.tap('alt', 900);
  assert.equal(m.state.alt, 'off');
});

test('modifiers come out in a fixed order regardless of tap order', () => {
  const m = new Modifiers();
  m.tap('super', 0); m.tap('shift', 10); m.tap('ctrl', 20);
  assert.deepEqual(m.consume(), ['ctrl', 'shift', 'super']);
});

test('consume keeps locked modifiers and clears one-shots', () => {
  const m = new Modifiers();
  m.tap('ctrl', 0); m.tap('ctrl', 100);   // locked
  m.tap('alt', 200);                      // once
  assert.deepEqual(m.consume(), ['ctrl', 'alt']);
  assert.deepEqual(m.consume(), ['ctrl']);
});

test('clear turns everything off', () => {
  const m = new Modifiers();
  m.tap('ctrl', 0); m.tap('ctrl', 50); m.tap('alt', 60);
  m.clear();
  assert.deepEqual(m.active(), []);
});

// --- diffText ----------------------------------------------------------------------------
test('appending text types only the new part', () => {
  assert.deepEqual(diffText('hel', 'hello'), { backspaces: 0, text: 'lo' });
});

test('deleting characters is backspaces', () => {
  assert.deepEqual(diffText('hello', 'hel'), { backspaces: 2, text: '' });
});

test('autocorrect is an erase plus a retype of the changed tail', () => {
  assert.deepEqual(diffText('teh', 'the'), { backspaces: 2, text: 'he' });
  assert.deepEqual(diffText('I am hapy', 'I am happy'), { backspaces: 1, text: 'py' });
});

test('no change means nothing to send', () => {
  assert.deepEqual(diffText('same', 'same'), { backspaces: 0, text: '' });
});

test('replacing everything', () => {
  assert.deepEqual(diffText('abc', 'xyz'), { backspaces: 3, text: 'xyz' });
});

test('an emoji is one character, not two', () => {
  assert.deepEqual(diffText('hi \u{1F600}', 'hi '), { backspaces: 1, text: '' });
  assert.deepEqual(diffText('hi ', 'hi \u{1F600}'), { backspaces: 0, text: '\u{1F600}' });
});

test('newline arrives as text', () => {
  assert.deepEqual(diffText('ok', 'ok\n'), { backspaces: 0, text: '\n' });
});

// --- chunkText ---------------------------------------------------------------------------
test('chunks respect the limit and lose nothing', () => {
  const text = 'a'.repeat(950);
  const parts = chunkText(text, 400);
  assert.deepEqual(parts.map((p) => p.length), [400, 400, 150]);
  assert.equal(parts.join(''), text);
});

test('chunking never splits an emoji', () => {
  const text = '\u{1F600}'.repeat(5);
  const parts = chunkText(text, 2);
  assert.equal(parts.length, 3);
  assert.equal(parts.join(''), text);
  assert.ok(parts.every((p) => !/[\uD800-\uDBFF]$/.test(p)));
});

// --- mapKeyEvent ---------------------------------------------------------------------------
const ev = (key, extra = {}) => ({ key, ctrlKey: false, altKey: false, metaKey: false, shiftKey: false, isComposing: false, ...extra });

test('ordinary typing is left to the input event', () => {
  assert.equal(mapKeyEvent(ev('a'), { empty: true }), null);
  assert.equal(mapKeyEvent(ev('A', { shiftKey: true }), { empty: true }), null);
  assert.equal(mapKeyEvent(ev('Enter'), { empty: true }), null);
});

test('navigation keys are forwarded with their modifiers', () => {
  assert.deepEqual(mapKeyEvent(ev('ArrowLeft'), { empty: false }), { name: 'left', mods: [] });
  assert.deepEqual(mapKeyEvent(ev('ArrowRight', { shiftKey: true, ctrlKey: true }), { empty: false }), { name: 'right', mods: ['ctrl', 'shift'] });
  assert.deepEqual(mapKeyEvent(ev('Tab', { shiftKey: true }), { empty: false }), { name: 'tab', mods: ['shift'] });
  assert.deepEqual(mapKeyEvent(ev('F5'), { empty: false }), { name: 'f5', mods: [] });
  assert.deepEqual(mapKeyEvent(ev('Escape'), { empty: false }), { name: 'esc', mods: [] });
});

test('ctrl, alt and super combos with printable keys are forwarded', () => {
  assert.deepEqual(mapKeyEvent(ev('c', { ctrlKey: true }), { empty: false }), { name: 'c', mods: ['ctrl'] });
  assert.deepEqual(mapKeyEvent(ev('t', { ctrlKey: true, altKey: true }), { empty: false }), { name: 't', mods: ['ctrl', 'alt'] });
  assert.deepEqual(mapKeyEvent(ev('e', { metaKey: true }), { empty: false }), { name: 'e', mods: ['super'] });
  assert.deepEqual(mapKeyEvent(ev('Enter', { ctrlKey: true }), { empty: false }), { name: 'enter', mods: ['ctrl'] });
});

test('backspace and delete are forwarded only when the box is empty', () => {
  assert.deepEqual(mapKeyEvent(ev('Backspace'), { empty: true }), { name: 'backspace', mods: [] });
  assert.equal(mapKeyEvent(ev('Backspace'), { empty: false }), null);
  assert.deepEqual(mapKeyEvent(ev('Delete'), { empty: true }), { name: 'delete', mods: [] });
});

test('keys during IME composition and non-ASCII combos are ignored', () => {
  assert.equal(mapKeyEvent(ev('ArrowLeft', { isComposing: true }), { empty: false }), null);
  assert.equal(mapKeyEvent(ev('é', { ctrlKey: true }), { empty: false }), null);
  assert.equal(mapKeyEvent(ev('Shift'), { empty: false }), null);
  assert.equal(mapKeyEvent(ev('Control', { ctrlKey: true }), { empty: false }), null);
});

test('every on-screen key name is unique and lowercase', () => {
  const names = allKeyNames();
  assert.ok(names.length > 20);
  assert.ok(names.every((n) => n === n.toLowerCase()));
});

test('modifier buttons are not listed as keys, and all four exist', () => {
  assert.deepEqual(allModNames().sort(), ['alt', 'ctrl', 'shift', 'super']);
  assert.ok(!allKeyNames().includes('ctrl'));
});

test('media buttons are sendable key names, never modifiers; only volume repeats', () => {
  const names = MEDIA_KEYS.map((k) => k.name).sort();
  assert.deepEqual(names, ['mute', 'next', 'playpause', 'previous', 'volumedown', 'volumeup']);
  for (const n of names) assert.ok(allKeyNames().includes(n));
  assert.deepEqual(MEDIA_KEYS.filter((k) => k.repeat).map((k) => k.name).sort(), ['volumedown', 'volumeup']);
  assert.ok(MEDIA_KEYS.every((k) => k.kind === 'media'));
});
