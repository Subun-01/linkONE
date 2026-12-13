// Pure logic for the Macros panel: no DOM, no network. Tested with plain Node.
// The phone only ever knows a macro's id, label and whether it needs a hold. The PC owns the
// actual keys / text / program (~/.config/linkone/macros.json), see docs/protocol.md.

export const MACRO_ERROR_TEXT = {
  not_armed: 'Hold the button until it fills.',
  too_soon: 'Released too early. Hold until the button fills.',
  expired: 'Took too long. Try again.',
  cooldown: 'Just ran that. Wait a moment.',
  unknown_macro: 'That macro no longer exists. Reopen Macros to refresh.',
  failed: 'The PC could not start it.',
};

export function deckMessage(msg) {
  if (msg.error === 'bad_config') return 'The macro file on the PC has an error. On the PC run:  linkone macro check';
  if (!msg.items || msg.items.length === 0) return 'No macros yet. On the PC run:  linkone macro init';
  return '';
}

export function macroResultMessage(msg, label) {
  if (msg.ok) return `Ran "${label || msg.id}".`;
  return MACRO_ERROR_TEXT[msg.error] || 'Failed.';
}

// Defensive: never trust the shape of a server message blindly when building buttons.
export function sanitizeItems(items) {
  if (!Array.isArray(items)) return [];
  return items
    .filter((i) => i && typeof i.id === 'string' && /^[a-z0-9][a-z0-9_-]{0,31}$/.test(i.id))
    .map((i) => ({
      id: i.id,
      label: typeof i.label === 'string' ? i.label.slice(0, 24) : i.id,
      confirm: i.confirm === true,
      holdMs: holdMsOf(i),
    }));
}

// The PC decides the hold length (macros.json "hold_ms"); clamp to the range it accepts.
export const DEFAULT_MACRO_HOLD_MS = 1000;
function holdMsOf(i) {
  const v = i.hold_ms;
  return Number.isInteger(v) ? Math.min(10000, Math.max(1000, v)) : DEFAULT_MACRO_HOLD_MS;
}
