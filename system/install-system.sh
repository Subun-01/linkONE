#!/usr/bin/env bash
# One-time, root-needed setup: let your login session use /dev/uinput. Run it once per PC.
#   system/install-system.sh              install
#   system/install-system.sh --uninstall  remove again
# This is the ONLY step that needs sudo, and it only installs two small text files.
# The linkONE services themselves never run as root.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# LINKONE_SYSTEM_PREFIX: install into a scratch dir instead of / (used by the tests; no sudo).
PREFIX="${LINKONE_SYSTEM_PREFIX:-}"
RULE_DST="$PREFIX/etc/udev/rules.d/60-linkone-uinput.rules"
MOD_DST="$PREFIX/etc/modules-load.d/linkone-uinput.conf"

as_root() {
  if [[ -n "$PREFIX" || $EUID -eq 0 ]]; then "$@"; else sudo "$@"; fi
}

if [[ "${1:-}" == "--uninstall" ]]; then
  as_root rm -f "$RULE_DST" "$MOD_DST"
  [[ -z "$PREFIX" ]] && as_root udevadm control --reload-rules
  echo "Removed linkONE's system files."
  exit 0
fi

changed=0
install_if_different() {  # idempotent: only touch the file when its content differs
  local src="$1" dst="$2"
  if [[ -f "$dst" ]] && cmp -s "$src" "$dst"; then return; fi
  as_root install -D -m 644 "$src" "$dst"
  changed=1
  echo "  installed $dst"
}

echo "Installing linkONE system files (needs sudo once)..."
install_if_different "$HERE/60-uinput.rules" "$RULE_DST"
install_if_different "$HERE/uinput.conf" "$MOD_DST"

if [[ -z "$PREFIX" ]]; then
  as_root modprobe uinput
  as_root udevadm control --reload-rules
  as_root udevadm trigger --subsystem-match=misc --sysname-match=uinput
  sleep 1
  if [[ -w /dev/uinput ]]; then
    echo "OK: /dev/uinput is writable by you."
  else
    echo "Installed, but /dev/uinput is not writable by this session yet."
    echo "Log out and back in once (the permission is granted per login session), then run:  linkone doctor"
  fi
fi
[[ $changed -eq 0 ]] && echo "Already up to date."
exit 0
