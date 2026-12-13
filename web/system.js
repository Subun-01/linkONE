// Pure logic for the Power panel: no DOM, no network. Tested with plain Node.
//
// Lock is a tap. Suspend and power off need a 3 second hold. The hold is only a convenience
// for the human: the server independently refuses a destructive action unless it saw a
// `system_arm` at least 2.5 s earlier on the same connection (docs/protocol.md).

export const HOLD_MS = 3000;

// `hold: true` actions must match the server's NEEDS_HOLD set (checked by a contract test).
export const SYSTEM_BUTTONS = [
  { action: 'lock', label: 'Lock', hold: false },
  { action: 'suspend', label: 'Suspend', hold: true },
  { action: 'poweroff', label: 'Power off', hold: true },
];

export class Hold {
  constructor(holdMs = HOLD_MS) {
    this.holdMs = holdMs;
    this.startedAt = null;
  }

  start(now) { this.startedAt = now; }
  cancel() { this.startedAt = null; }
  get active() { return this.startedAt !== null; }

  // 0..1, for the progress fill.
  progress(now) {
    if (this.startedAt === null) return 0;
    return Math.min(1, Math.max(0, (now - this.startedAt) / this.holdMs));
  }

  done(now) { return this.startedAt !== null && now - this.startedAt >= this.holdMs; }
}

export const RESULT_TEXT = {
  lock: 'Locked.',
  suspend: 'Suspending the PC...',
  poweroff: 'Powering off the PC...',
};
export const ERROR_TEXT = {
  not_armed: 'Hold the button for 3 seconds.',
  too_soon: 'Released too early. Hold for 3 seconds.',
  expired: 'Took too long. Try again.',
  cooldown: 'Just did that. Wait a few seconds.',
  failed: 'The PC refused the command.',
};

export function resultMessage(msg) {
  if (msg.ok) return RESULT_TEXT[msg.action] || 'Done.';
  return ERROR_TEXT[msg.error] || 'Failed.';
}
