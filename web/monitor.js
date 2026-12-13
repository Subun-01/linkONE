// Pure formatting for the Monitor panel: no DOM, no network. Tested with plain Node.
// The server sends raw numbers (bytes, bytes/s, percent, seconds); the phone decides how to show them.

const UNITS = ['B', 'KB', 'MB', 'GB', 'TB'];

export function formatBytes(n) {
  if (n === null || n === undefined || !Number.isFinite(n)) return '–';
  let i = 0;
  let v = n;
  while (v >= 1024 && i < UNITS.length - 1) { v /= 1024; i++; }
  return `${v >= 10 || i === 0 ? Math.round(v) : v.toFixed(1)} ${UNITS[i]}`;
}

export function formatRate(n) {
  return n === null || n === undefined ? '–' : `${formatBytes(n)}/s`;
}

export function formatUptime(s) {
  if (!Number.isFinite(s)) return '–';
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  return `${m}m`;
}

export function percent(used, total) {
  if (!Number.isFinite(used) || !Number.isFinite(total) || total <= 0) return null;
  return Math.max(0, Math.min(100, (100 * used) / total));
}

// The rows the panel shows: [label, text, barPercent or null].
export function rows(s) {
  const pct = (p) => (p === null || p === undefined ? '–' : `${Math.round(p)}%`);
  const mem = percent(s.mem_used, s.mem_total);
  const disk = percent(s.disk_used, s.disk_total);
  const out = [
    ['CPU', pct(s.cpu), s.cpu ?? null],
    ['Memory', `${formatBytes(s.mem_used)} / ${formatBytes(s.mem_total)}`, mem],
  ];
  if (s.swap_total > 0) out.push(['Swap', `${formatBytes(s.swap_used)} / ${formatBytes(s.swap_total)}`, percent(s.swap_used, s.swap_total)]);
  if (s.temp_c !== null && s.temp_c !== undefined) out.push(['CPU temp', `${s.temp_c.toFixed(0)} °C`, Math.min(100, s.temp_c)]);
  if (s.battery) out.push(['Battery', `${s.battery.percent}% (${s.battery.status})`, s.battery.percent]);
  out.push(['Network', `↓ ${formatRate(s.net_rx)}  ↑ ${formatRate(s.net_tx)}`, null]);
  out.push(['Disk /', `${formatBytes(s.disk_used)} / ${formatBytes(s.disk_total)}`, disk]);
  if (Array.isArray(s.load)) out.push(['Load', s.load.map((x) => x.toFixed(2)).join('  '), null]);
  out.push(['Uptime', formatUptime(s.uptime), null]);
  return out;
}
