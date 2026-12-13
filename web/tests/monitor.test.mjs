import test from 'node:test';
import assert from 'node:assert/strict';
import { formatBytes, formatRate, formatUptime, percent, rows } from '../monitor.js';

test('bytes use binary units with sensible precision', () => {
  assert.equal(formatBytes(0), '0 B');
  assert.equal(formatBytes(1023), '1023 B');
  assert.equal(formatBytes(1536), '1.5 KB');
  assert.equal(formatBytes(7471476736), '7.0 GB');
  assert.equal(formatBytes(501809635328), '467 GB');
  assert.equal(formatBytes(null), '–');
  assert.equal(formatRate(2048), '2.0 KB/s');
  assert.equal(formatRate(null), '–');
});

test('uptime and percent', () => {
  assert.equal(formatUptime(59), '0m');
  assert.equal(formatUptime(3725), '1h 2m');
  assert.equal(formatUptime(90000), '1d 1h');
  assert.equal(percent(1, 4), 25);
  assert.equal(percent(5, 0), null);
  assert.equal(percent(9, 4), 100);
});

test('rows tolerate a first sample with nulls and hide absent sensors', () => {
  const r = rows({ cpu: null, cores: [], mem_used: 1, mem_total: 2, swap_used: 0, swap_total: 0, load: null,
    temp_c: null, battery: null, net_rx: null, net_tx: null, disk_used: null, disk_total: null, uptime: 61 });
  const labels = r.map((x) => x[0]);
  assert.deepEqual(labels, ['CPU', 'Memory', 'Network', 'Disk /', 'Uptime']);
  assert.equal(r[0][1], '–');
  assert.equal(r[1][2], 50);
});

test('rows show battery, temperature and swap when present', () => {
  const r = rows({ cpu: 12.6, cores: [1], mem_used: 1, mem_total: 2, swap_used: 1, swap_total: 4, load: [0.5, 0.25, 0.1],
    temp_c: 49, battery: { percent: 80, status: 'Charging' }, net_rx: 0, net_tx: 0, disk_used: 1, disk_total: 2, uptime: 10 });
  const byLabel = Object.fromEntries(r.map((x) => [x[0], x[1]]));
  assert.equal(byLabel.CPU, '13%');
  assert.equal(byLabel['CPU temp'], '49 °C');
  assert.equal(byLabel.Battery, '80% (Charging)');
  assert.equal(byLabel.Load, '0.50  0.25  0.10');
  assert.ok('Swap' in byLabel);
});
