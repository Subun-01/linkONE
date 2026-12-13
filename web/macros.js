// Pure logic for the Macros panel: no DOM, no network. Tested with plain Node.
// The phone only ever knows a macro's id, label and whether it needs a hold. The PC owns the
// actual keys / text / program (~/.config/linkone/macros.json), see docs/protocol.md.

export const MACRO_ERROR_TEXT = {
  not_armed: 'Hold the button for 3 seconds.',
  too_soon: 'Released too early. Hold for 3 seconds.',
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
    .map((i) => ({ id: i.id, label: typeof i.label === 'string' ? i.label.slice(0, 24) : i.id, confirm: i.confirm === true }));
}
