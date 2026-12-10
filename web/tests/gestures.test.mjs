import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Batcher, Gestures } from '../gestures.js';

// Records every call the gesture engine makes, in order.
function rig(options) {
  const log = [];
  const g = new Gestures(
    {
      move: (dx, dy) => log.push(['move', dx, dy]),
      scroll: (dx, dy) => log.push(['scroll', dx, dy]),
      button: (b, down) => log.push(['button', b, down]),
    },
    options,
  );
  return { g, log };
}
const f = (id, x, y) => ({ id, x, y });

test('a short stationary touch is a left click', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 100, 100)], 0);
  g.touchEnd([], 80);
  assert.deepEqual(log, [['button', 0, true], ['button', 0, false]]);
});

test('a long press is not a click', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 100, 100)], 0);
  g.touchEnd([], 600);
  assert.deepEqual(log, []);
});

test('tiny jitter during a tap does not move the cursor or cancel the click', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 100, 100)], 0);
  g.touchMove([f(1, 103, 102)], 20);
  g.touchEnd([], 90);
  assert.deepEqual(log, [['button', 0, true], ['button', 0, false]]);
});

test('drag moves by the finger delta, including the movement held back before the slop', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 0, 0)], 0);
  g.touchMove([f(1, 6, 0)], 10);   // inside slop: held back
  g.touchMove([f(1, 14, 0)], 20);  // leaves slop: releases 14 total
  g.touchMove([f(1, 20, 3)], 30);
  g.touchEnd([], 400);
  assert.deepEqual(log, [['move', 14, 0], ['move', 6, 3]]);
});

test('total movement is conserved (no pixel lost to the tap slop)', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 0, 0)], 0);
  let x = 0;
  for (let i = 0; i < 40; i++) { x += 2; g.touchMove([f(1, x, 0)], 10 + i); }
  g.touchEnd([], 500);
  const total = log.filter((e) => e[0] === 'move').reduce((s, e) => s + e[1], 0);
  assert.equal(total, 80);
});

test('two-finger tap is a right click', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 100, 100)], 0);
  g.touchStart([f(1, 100, 100), f(2, 160, 100)], 10);
  g.touchEnd([f(1, 100, 100)], 90);
  g.touchEnd([], 100);
  assert.deepEqual(log, [['button', 1, true], ['button', 1, false]]);
});

test('three-finger touch never clicks', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 0, 0)], 0);
  g.touchStart([f(1, 0, 0), f(2, 50, 0)], 5);
  g.touchStart([f(1, 0, 0), f(2, 50, 0), f(3, 100, 0)], 10);
  g.touchEnd([f(1, 0, 0), f(2, 50, 0)], 60);
  g.touchEnd([f(1, 0, 0)], 70);
  g.touchEnd([], 80);
  assert.deepEqual(log, []);
});

test('two-finger drag scrolls by the centroid movement and does not click', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 100, 100)], 0);
  g.touchStart([f(1, 100, 100), f(2, 160, 100)], 5);
  g.touchMove([f(1, 100, 120), f(2, 160, 120)], 20);  // 20px: past slop, releases 20
  g.touchMove([f(1, 100, 150), f(2, 160, 150)], 40);
  g.touchEnd([f(1, 100, 150)], 300);
  g.touchEnd([], 310);
  assert.deepEqual(log, [['scroll', 0, 20], ['scroll', 0, 30]]);
});

test('lifting one finger after a scroll leaves the other inert (no jump, no click)', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 0, 0)], 0);
  g.touchStart([f(1, 0, 0), f(2, 50, 0)], 5);
  g.touchMove([f(1, 0, 40), f(2, 50, 40)], 20);
  g.touchEnd([f(1, 0, 40)], 100);
  g.touchMove([f(1, 90, 90)], 120);
  g.touchEnd([], 200);
  assert.deepEqual(log, [['scroll', 0, 40]]);
});

test('tap then touch-and-drag holds the left button, and releases it at the end', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 50, 50)], 0);
  g.touchEnd([], 60);                 // tap: click
  log.length = 0;
  g.touchStart([f(2, 50, 50)], 150);  // within 300ms: arms the drag
  g.touchMove([f(2, 70, 50)], 170);
  g.touchMove([f(2, 90, 50)], 190);
  g.touchEnd([], 400);
  assert.deepEqual(log, [['button', 0, true], ['move', 20, 0], ['move', 20, 0], ['button', 0, false]]);
});

test('a second tap that is too late does not start a drag', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 50, 50)], 0);
  g.touchEnd([], 60);
  log.length = 0;
  g.touchStart([f(2, 50, 50)], 900);
  g.touchMove([f(2, 90, 50)], 920);
  g.touchEnd([], 950);
  assert.deepEqual(log, [['move', 40, 0]]);
});

test('double tap is two clicks, and a third quick touch does not arm a drag', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 0, 0)], 0);   g.touchEnd([], 50);
  g.touchStart([f(2, 0, 0)], 120); g.touchEnd([], 170);
  assert.deepEqual(log.filter((e) => e[0] === 'button' && e[2]).length, 2);
  log.length = 0;
  g.touchStart([f(3, 0, 0)], 240);
  g.touchMove([f(3, 40, 0)], 260);
  g.touchEnd([], 300);
  assert.deepEqual(log, [['move', 40, 0]]);
});

test('cancel during a drag releases the button', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 0, 0)], 0);
  g.touchEnd([], 40);
  log.length = 0;
  g.touchStart([f(2, 0, 0)], 100);
  g.touchMove([f(2, 30, 0)], 120);
  g.cancel();
  assert.deepEqual(log, [['button', 0, true], ['move', 30, 0], ['button', 0, false]]);
});

test('a second finger during a drag releases the button', () => {
  const { g, log } = rig();
  g.touchStart([f(1, 0, 0)], 0);
  g.touchEnd([], 40);
  log.length = 0;
  g.touchStart([f(2, 0, 0)], 100);
  g.touchMove([f(2, 30, 0)], 120);
  g.touchStart([f(2, 30, 0), f(3, 80, 0)], 140);
  assert.deepEqual(log.slice(-1), [['button', 0, false]]);
});

// --- Batcher -------------------------------------------------------------------------

test('batcher sends whole numbers only and carries the remainder', () => {
  const b = new Batcher();
  b.sensitivity = 1.5;
  const sent = [];
  const sink = { move: (x, y) => sent.push([x, y]), scroll: () => {} };
  for (let i = 0; i < 10; i++) { b.addMove(1, 0); b.flush(sink); }  // 1 * 1.5 per frame
  const total = sent.reduce((s, m) => s + m[0], 0);
  assert.equal(total, 15);                      // 10 * 1.5, nothing lost to rounding
  assert.ok(sent.every(([x]) => Number.isInteger(x)));
});

test('batcher coalesces many touch events into one frame', () => {
  const b = new Batcher();
  b.sensitivity = 1;
  const sent = [];
  for (let i = 0; i < 5; i++) b.addMove(3, -1);
  b.flush({ move: (x, y) => sent.push([x, y]), scroll: () => {} });
  assert.deepEqual(sent, [[15, -5]]);
});

test('batcher clamps to the server limit', () => {
  const b = new Batcher();
  b.sensitivity = 1;
  const sent = [];
  b.addMove(5000, -5000);
  b.flush({ move: (x, y) => sent.push([x, y]), scroll: () => {} });
  assert.deepEqual(sent, [[1000, -1000]]);
});

test('natural scrolling: fingers up scrolls the wheel down; setting flips it', () => {
  const b = new Batcher();
  b.scrollStepPx = 40;
  const sent = [];
  const sink = { move: () => {}, scroll: (v, h) => sent.push([v, h]) };
  b.addScroll(0, -80);
  b.flush(sink);
  b.naturalScroll = false;
  b.addScroll(0, -80);
  b.flush(sink);
  assert.deepEqual(sent, [[-2, 0], [2, 0]]);
});

test('small scroll movements accumulate until a whole notch', () => {
  const b = new Batcher();
  b.scrollStepPx = 40;
  const sent = [];
  const sink = { move: () => {}, scroll: (v, h) => sent.push([v, h]) };
  for (let i = 0; i < 5; i++) { b.addScroll(0, 10); b.flush(sink); }
  assert.deepEqual(sent, [[1, 0]]);  // 50px of finger travel = one notch, 10px left over
});
