import test from 'node:test';
import assert from 'node:assert/strict';
import { ABS_MAX, LONG_PRESS_MS, MIRROR_TEXT, SCROLL_STEP_PX, TouchScreen, mirrorMessage, toAbs } from '../touchscreen.js';

const P = (id, x, y, fx = x / 1000, fy = y / 1000) => ({ id, x, y, fx, fy });

test('toAbs maps fractions to 0..65535 and clamps', () => {
  assert.deepEqual(toAbs(0, 1), [0, ABS_MAX]);
  assert.deepEqual(toAbs(0.5, 0.25), [32768, 16384]);
  assert.deepEqual(toAbs(-0.2, 1.7), [0, ABS_MAX]);
});

test('a quick tap moves there and left-clicks', () => {
  const ts = new TouchScreen();
  assert.deepEqual(ts.down(P(1, 500, 250), 0), []);
  assert.deepEqual(ts.up(P(1, 502, 251), 120), [
    { abs: toAbs(0.5, 0.25) }, { button: 0, down: true }, { button: 0, down: false }]);
  assert.equal(ts.mode, 'idle');
});

test('a long press without moving right-clicks', () => {
  const ts = new TouchScreen();
  ts.down(P(1, 100, 100), 0);
  const out = ts.up(P(1, 103, 98), LONG_PRESS_MS + 10);
  assert.deepEqual(out.slice(1), [{ button: 1, down: true }, { button: 1, down: false }]);
});

test('moving past the slop becomes a drag: press, follow, release', () => {
  const ts = new TouchScreen();
  ts.down(P(1, 100, 100), 0);
  assert.deepEqual(ts.move(P(1, 105, 100)), []);                       // jitter
  assert.deepEqual(ts.move(P(1, 200, 100)), [{ abs: toAbs(0.1, 0.1) }, { button: 0, down: true }, { abs: toAbs(0.2, 0.1) }]);
  assert.deepEqual(ts.move(P(1, 300, 150)), [{ abs: toAbs(0.3, 0.15) }]);
  assert.deepEqual(ts.up(P(1, 300, 150), 900), [{ abs: toAbs(0.3, 0.15) }, { button: 0, down: false }]);
});

test('a second finger during a drag releases the button first, then scrolls', () => {
  const ts = new TouchScreen();
  ts.down(P(1, 100, 100), 0);
  ts.move(P(1, 200, 100));
  const out = ts.down(P(2, 300, 100), 50);
  assert.deepEqual(out[1], { button: 0, down: false });
  assert.equal(ts.mode, 'scroll');
});

test('two fingers scroll naturally: up = wheel down, left = wheel right', () => {
  const ts = new TouchScreen();
  ts.down(P(1, 100, 500), 0);
  ts.down(P(2, 200, 500), 10);
  assert.deepEqual(ts.move(P(1, 100, 500 - 2 * SCROLL_STEP_PX)), [{ scroll: [-1, 0] }]);   // centroid moved half
  assert.deepEqual(ts.move(P(2, 200, 500 - 2 * SCROLL_STEP_PX)), [{ scroll: [-1, 0] }]);
  const h = ts.move(P(1, 100 - 2 * SCROLL_STEP_PX, 440));
  assert.deepEqual(h, [{ scroll: [0, 1] }]);
  assert.deepEqual(ts.up(P(1, 0, 0), 100), []);                         // lifting fingers never clicks
  assert.deepEqual(ts.up(P(2, 0, 0), 110), []);
  assert.equal(ts.mode, 'idle');
});

test('cancel during a drag releases the button; otherwise does nothing', () => {
  const ts = new TouchScreen();
  ts.down(P(1, 0, 0), 0);
  ts.move(P(1, 100, 0));
  assert.deepEqual(ts.cancel(), [{ button: 0, down: false }]);
  assert.deepEqual(ts.cancel(), []);
});

test('unknown pointer ids are ignored', () => {
  const ts = new TouchScreen();
  assert.deepEqual(ts.move(P(9, 1, 1)), []);
  assert.deepEqual(ts.up(P(9, 1, 1), 5), []);
});

test('mirror messages: errors win, every server error has text', () => {
  assert.match(mirrorMessage({ state: 'waiting' }), /Allow screen sharing/);
  assert.match(mirrorMessage({ state: 'off', error: 'denied' }), /declined/);
  for (const e of ['busy', 'unavailable', 'capture_ended', 'capture_failed', 'timeout', 'no_portal', 'missing_gstreamer'])
    assert.ok(MIRROR_TEXT[e], e);
  assert.equal(mirrorMessage({ state: 'off', error: 'something-new' }), 'Screen capture stopped.');
});
