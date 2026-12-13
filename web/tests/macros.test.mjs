import test from 'node:test';
import assert from 'node:assert/strict';
import { MACRO_ERROR_TEXT, deckMessage, macroResultMessage, sanitizeItems } from '../macros.js';

test('every server error code has a human message', () => {
  for (const c of ['not_armed', 'too_soon', 'expired', 'cooldown', 'unknown_macro', 'failed']) assert.ok(MACRO_ERROR_TEXT[c], c);
  assert.equal(macroResultMessage({ ok: false, error: '???' }), 'Failed.');
  assert.equal(macroResultMessage({ ok: true, id: 'term' }, 'Terminal'), 'Ran "Terminal".');
});

test('deck messages point at the right PC command', () => {
  assert.match(deckMessage({ items: [], error: 'bad_config' }), /linkone macro check/);
  assert.match(deckMessage({ items: [] }), /linkone macro init/);
  assert.equal(deckMessage({ items: [{ id: 'a', label: 'A', confirm: false }] }), '');
});

test('sanitizeItems drops malformed entries and clamps labels', () => {
  const out = sanitizeItems([
    { id: 'ok', label: 'Fine', confirm: true },
    { id: '../x', label: 'bad id' },
    { id: 5 }, null, 'str',
    { id: 'long', label: 'L'.repeat(100), confirm: 'yes' },
    { id: 'nolabel' },
  ]);
  assert.deepEqual(out.map((i) => i.id), ['ok', 'long', 'nolabel']);
  assert.equal(out[1].label.length, 24);
  assert.equal(out[1].confirm, false);           // only literal true means hold
  assert.equal(out[2].label, 'nolabel');
  assert.deepEqual(sanitizeItems('nope'), []);
});
