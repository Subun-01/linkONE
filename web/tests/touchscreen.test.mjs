import test from 'node:test';
import assert from 'node:assert/strict';
import { ABS_MAX, DOUBLE_MS, LONG_MS, MIRROR_TEXT, SCROLL_STEP_PX, TAP_MS, TouchScreen, mirrorMessage, toAbs } from '../touchscreen.js';

const P = (id, x, y, fx = x / 1000, fy = y / 1000) => ({ id, x, y, fx, fy });
const clicks = (acts) => acts.filter((a) => a.button !== undefined);

test('toAbs maps fractions to 0..65535 and clamps', () => {
  assert.deepEqual(toAbs(0, 1), [0, ABS_MAX]);
  assert.deepEqual(toAbs(0.5, 0.25), [32768, 16384]);
  assert.deepEqual(toAbs(-0.2, 1.7), [0, ABS_MAX]);
});

test('a single tap only points: the pointer moves there, NOTHING is clicked', () => {
  const ts = new TouchScreen('pad');
  assert.deepEqual(ts.down(P(1, 500, 250), 0), [{ abs: toAbs(0.5, 0.25) }]);
  assert.deepEqual(ts.up(P(1, 500, 250), 100), []);
});

test('resting or sliding one finger never clicks, however long', () => {
  const ts = new TouchScreen('pad');
  const all = [...ts.down(P(1, 100, 100), 0), ...ts.move(P(1, 300, 200)), ...ts.move(P(1, 600, 400)), ...ts.up(P(1, 600, 400), 5000)];
  assert.deepEqual(clicks(all), []);
  assert.deepEqual(all.filter((a) => a.abs).at(-1), { abs: toAbs(0.6, 0.4) });   // the pointer followed the finger
});

test('a long press without moving is not a click either', () => {
  const ts = new TouchScreen('pad');
  ts.down(P(1, 100, 100), 0);
  assert.deepEqual(ts.up(P(1, 100, 100), 2000), []);
});

test('double tap = left click at the second tap position', () => {
  const ts = new TouchScreen('pad');
  ts.down(P(1, 500, 250), 0); ts.up(P(1, 500, 250), 80);
  assert.deepEqual(ts.down(P(1, 505, 252), 200), [{ abs: toAbs(0.505, 0.252) }]);
  assert.deepEqual(ts.up(P(1, 505, 252), 270), [
    { abs: toAbs(0.505, 0.252) }, { button: 0, down: true }, { button: 0, down: false }]);
});

test('two taps too far apart in time or space are two separate points, not a double tap', () => {
  let ts = new TouchScreen('pad');
  ts.down(P(1, 500, 250), 0); ts.up(P(1, 500, 250), 80);
  ts.down(P(1, 500, 250), 80 + DOUBLE_MS + 50);
  assert.deepEqual(clicks(ts.up(P(1, 500, 250), 80 + DOUBLE_MS + 120)), []);
  ts = new TouchScreen('pad');
  ts.down(P(1, 100, 100), 0); ts.up(P(1, 100, 100), 80);
  ts.down(P(1, 400, 400), 150);
  assert.deepEqual(clicks(ts.up(P(1, 400, 400), 220)), []);
});

test('a tap that moved is not part of a double tap', () => {
  const ts = new TouchScreen('pad');
  ts.down(P(1, 500, 250), 0); ts.move(P(1, 560, 250)); ts.up(P(1, 560, 250), 80);
  ts.down(P(1, 560, 250), 150);
  assert.deepEqual(clicks(ts.up(P(1, 560, 250), 220)), []);
});

test('double tap, hold and drag: button down, follows the finger, button up at release', () => {
  const ts = new TouchScreen('pad');
  ts.down(P(1, 100, 100), 0); ts.up(P(1, 100, 100), 70);
  ts.down(P(1, 100, 100), 150);
  assert.deepEqual(ts.move(P(1, 104, 100)), []);                                  // jitter
  assert.deepEqual(ts.move(P(1, 200, 100)), [{ button: 0, down: true }, { abs: toAbs(0.2, 0.1) }]);
  assert.deepEqual(ts.move(P(1, 300, 150)), [{ abs: toAbs(0.3, 0.15) }]);
  assert.deepEqual(ts.up(P(1, 300, 150), 900), [{ abs: toAbs(0.3, 0.15) }, { button: 0, down: false }]);
});

test('a third touch right after a double tap starts fresh (no accidental second click)', () => {
  const ts = new TouchScreen('pad');
  ts.down(P(1, 100, 100), 0); ts.up(P(1, 100, 100), 60);
  ts.down(P(1, 100, 100), 120); ts.up(P(1, 100, 100), 170);                       // click
  ts.down(P(1, 100, 100), 230);
  assert.deepEqual(clicks(ts.up(P(1, 100, 100), 280)), []);
});

test('two-finger tap = right click at the current pointer position', () => {
  const ts = new TouchScreen('pad');
  ts.down(P(1, 400, 300), 0); ts.up(P(1, 400, 300), 60);                          // pointer parked at 0.4/0.3
  ts.down(P(1, 100, 500), 1000); ts.down(P(2, 200, 500), 1010);
  assert.deepEqual(ts.up(P(1, 100, 500), 1100), [{ abs: toAbs(0.1, 0.5) }, { button: 1, down: true }, { button: 1, down: false }]);
  assert.deepEqual(ts.up(P(2, 200, 500), 1110), []);                              // the other finger does nothing
  assert.equal(ts.mode, 'idle');
});

test('a slow two-finger touch is not a right click', () => {
  const ts = new TouchScreen('pad');
  ts.down(P(1, 100, 500), 0); ts.down(P(2, 200, 500), 10);
  assert.deepEqual(ts.up(P(1, 100, 500), TAP_MS + 200), []);
});

test('two fingers scroll naturally and never click when they lift', () => {
  const ts = new TouchScreen('pad');
  ts.down(P(1, 100, 500), 0); ts.down(P(2, 200, 500), 10);
  assert.deepEqual(ts.move(P(1, 100, 500 - 2 * SCROLL_STEP_PX)), [{ scroll: [-1, 0] }]);
  assert.deepEqual(ts.move(P(2, 200, 500 - 2 * SCROLL_STEP_PX)), [{ scroll: [-1, 0] }]);
  assert.deepEqual(ts.move(P(1, 100 - 2 * SCROLL_STEP_PX, 440)), [{ scroll: [0, 1] }]);
  assert.deepEqual(ts.up(P(1, 0, 0), 600), []);
  assert.deepEqual(ts.up(P(2, 0, 0), 610), []);
});

test('a second finger during a drag releases the button first', () => {
  const ts = new TouchScreen('pad');
  ts.down(P(1, 100, 100), 0); ts.up(P(1, 100, 100), 60); ts.down(P(1, 100, 100), 120);
  ts.move(P(1, 300, 100));
  assert.deepEqual(ts.down(P(2, 500, 100), 400), [{ button: 0, down: false }]);
  assert.equal(ts.mode, 'scroll');
});

test('cancel releases a held button and forgets the pending double tap', () => {
  const ts = new TouchScreen('pad');
  ts.down(P(1, 100, 100), 0); ts.up(P(1, 100, 100), 60); ts.down(P(1, 100, 100), 120); ts.move(P(1, 300, 100));
  assert.deepEqual(ts.cancel(), [{ button: 0, down: false }]);
  assert.deepEqual(ts.cancel(), []);
  ts.down(P(1, 100, 100), 150);                                                   // would have been a double tap
  assert.deepEqual(clicks(ts.up(P(1, 100, 100), 200)), []);
});

test('unknown pointer ids are ignored', () => {
  const ts = new TouchScreen('pad');
  assert.deepEqual(ts.move(P(9, 1, 1)), []);
  assert.deepEqual(ts.up(P(9, 1, 1), 5), []);
});

test('mirror messages: errors win, every server error has text', () => {
  assert.match(mirrorMessage({ state: 'waiting' }), /Allow screen sharing/);
  assert.match(mirrorMessage({ state: 'off', error: 'denied' }), /declined/);
  for (const e of ['busy', 'unavailable', 'capture_ended', 'capture_failed', 'timeout', 'no_portal', 'missing_gstreamer']) assert.ok(MIRROR_TEXT[e], e);
  assert.equal(mirrorMessage({ state: 'off', error: 'something-new' }), 'Screen capture stopped.');
});


// ---- screen style (the default): like a phone / touch laptop ------------------------------------
const S = () => new TouchScreen();      // default style

test('default style is the touchscreen one', () => {
  assert.equal(new TouchScreen().style, 'screen');
});

test('screen: a tap clicks right there, a second tap clicks again (no double-tap needed)', () => {
  const ts = S();
  assert.deepEqual(ts.down(P(1, 500, 250), 0), []);
  assert.deepEqual(ts.up(P(1, 500, 250), 90), [{ abs: toAbs(0.5, 0.25) }, { button: 0, down: true }, { button: 0, down: false }]);
  ts.down(P(1, 100, 100), 400);
  assert.equal(clicks(ts.up(P(1, 100, 100), 470)).length, 2);
});

test('screen: a quick swipe scrolls like a phone (content follows the finger) and never clicks', () => {
  const ts = S();
  ts.down(P(1, 200, 500), 0);
  const all = [];
  for (let i = 1; i <= 6; i++) all.push(...ts.move(P(1, 200, 500 - i * 20), 20 * i));        // finger moves UP
  all.push(...ts.up(P(1, 200, 380), 140));
  assert.deepEqual(clicks(all), []);
  const total = all.filter((a) => a.scroll).reduce((n, a) => n + a.scroll[0], 0);
  assert.equal(total, -4);                                                                    // 120 px up = 4 notches down
});

test('screen: swiping the finger sideways scrolls horizontally, natural direction', () => {
  const ts = S();
  ts.down(P(1, 400, 300), 0);
  const out = ts.move(P(1, 400 - 2 * SCROLL_STEP_PX, 300), 40);
  assert.deepEqual(out, [{ scroll: [0, 2] }]);
});

test('screen: jitter below the slop is still a tap', () => {
  const ts = S();
  ts.down(P(1, 300, 300), 0);
  ts.move(P(1, 304, 297), 30);
  assert.equal(clicks(ts.up(P(1, 304, 297), 90)).length, 2);
});

test('screen: long press then lift = right click, and tick reports the haptic moment once', () => {
  const ts = S();
  ts.down(P(1, 500, 250), 0);
  assert.deepEqual(ts.tick(LONG_MS - 10), []);
  assert.deepEqual(ts.tick(LONG_MS + 5), [{ haptic: true }]);
  assert.deepEqual(ts.tick(LONG_MS + 60), []);                                  // only once
  assert.deepEqual(ts.up(P(1, 500, 250), LONG_MS + 100), [
    { abs: toAbs(0.5, 0.25) }, { button: 1, down: true }, { button: 1, down: false }]);
});

test('screen: long press then move = drag from where you pressed, released on lift', () => {
  const ts = S();
  ts.down(P(1, 100, 100), 0);
  ts.tick(LONG_MS + 1);
  assert.deepEqual(ts.move(P(1, 104, 100), LONG_MS + 20), []);                  // jitter
  assert.deepEqual(ts.move(P(1, 200, 100), LONG_MS + 40), [
    { abs: toAbs(0.1, 0.1) }, { button: 0, down: true }, { abs: toAbs(0.2, 0.1) }]);
  assert.deepEqual(ts.move(P(1, 300, 150), LONG_MS + 80), [{ abs: toAbs(0.3, 0.15) }]);
  assert.deepEqual(ts.up(P(1, 300, 150), LONG_MS + 900), [{ abs: toAbs(0.3, 0.15) }, { button: 0, down: false }]);
});

test('screen: moving after the long-press time, even without a tick, still drags (no timer needed)', () => {
  const ts = S();
  ts.down(P(1, 100, 100), 0);
  const out = ts.move(P(1, 220, 100), LONG_MS + 50);
  assert.deepEqual(out[1], { button: 0, down: true });
});

test('screen: a second finger abandons a pending tap: two-finger scroll, no click', () => {
  const ts = S();
  ts.down(P(1, 100, 500), 0);
  ts.down(P(2, 200, 500), 20);
  assert.equal(ts.mode, 'scroll');
  const out = ts.move(P(1, 100, 500 - 2 * SCROLL_STEP_PX), 60);
  assert.deepEqual(out, [{ scroll: [-1, 0] }]);
  assert.deepEqual(clicks([...ts.up(P(1, 0, 0), 120), ...ts.up(P(2, 0, 0), 130)]), []);
});

test('screen: two-finger tap right-clicks', () => {
  const ts = S();
  ts.down(P(1, 300, 300), 0); ts.up(P(1, 300, 300), 50);                        // a click parks the pointer
  ts.down(P(1, 100, 500), 1000); ts.down(P(2, 200, 500), 1010);
  assert.deepEqual(ts.up(P(1, 100, 500), 1100), [{ abs: toAbs(0.1, 0.5) }, { button: 1, down: true }, { button: 1, down: false }]);
});

test('screen: a second finger during a long-press drag releases the button first', () => {
  const ts = S();
  ts.down(P(1, 100, 100), 0); ts.tick(LONG_MS + 1); ts.move(P(1, 300, 100), LONG_MS + 30);
  assert.deepEqual(ts.down(P(2, 500, 100), LONG_MS + 400), [{ button: 0, down: false }]);
});

test('screen: cancel mid-drag releases the button; mid-swipe or mid-press sends nothing', () => {
  let ts = S();
  ts.down(P(1, 100, 100), 0); ts.tick(LONG_MS + 1); ts.move(P(1, 300, 100), LONG_MS + 30);
  assert.deepEqual(ts.cancel(), [{ button: 0, down: false }]);
  ts = S();
  ts.down(P(1, 100, 100), 0);
  assert.deepEqual(ts.cancel(), []);
});
