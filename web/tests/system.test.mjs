import test from 'node:test';
import assert from 'node:assert/strict';
import { ERROR_TEXT, HOLD_MS, Hold, RESULT_TEXT, SYSTEM_BUTTONS, resultMessage } from '../system.js';

test('hold is 3 seconds and progress runs 0 to 1', () => {
  assert.equal(HOLD_MS, 3000);
  const h = new Hold();
  assert.equal(h.progress(0), 0);
  h.start(1000);
  assert.equal(h.progress(1000), 0);
  assert.equal(h.progress(2500), 0.5);
  assert.equal(h.progress(9999), 1);
});

test('done only after the full hold, and cancel resets it', () => {
  const h = new Hold();
  assert.equal(h.done(5000), false);          // never started
  h.start(0);
  assert.equal(h.done(2999), false);
  assert.equal(h.done(3000), true);
  h.cancel();
  assert.equal(h.done(9000), false);
  assert.equal(h.active, false);
});

test('the phone hold is longer than the server minimum (2.5 s), so a real hold always passes', () => {
  assert.ok(HOLD_MS / 1000 > 2.5);
});

test('only suspend and poweroff need a hold; lock does not', () => {
  const byAction = Object.fromEntries(SYSTEM_BUTTONS.map((b) => [b.action, b.hold]));
  assert.deepEqual(byAction, { lock: false, suspend: true, poweroff: true });
});

test('every server error code has a human message', () => {
  for (const code of ['not_armed', 'too_soon', 'expired', 'cooldown', 'failed']) assert.ok(ERROR_TEXT[code], code);
  for (const a of ['lock', 'suspend', 'poweroff']) assert.ok(RESULT_TEXT[a], a);
  assert.equal(resultMessage({ ok: false, error: 'weird' }), 'Failed.');
  assert.equal(resultMessage({ ok: true, action: 'lock' }), 'Locked.');
});
