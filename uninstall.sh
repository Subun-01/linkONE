#!/usr/bin/env bash
# Remove linkONE from this user's account.  --purge also deletes paired phones (re-pairing needed).
set -euo pipefail
BIN_DIR="$HOME/.local/bin"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/linkone"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/linkone"

if [[ "${LINKONE_SKIP_SYSTEMD:-0}" != "1" ]]; then
  systemctl --user disable --now linkone-server.service linkone-engine.service 2>/dev/null || true
fi
rm -f "$UNIT_DIR/linkone-server.service" "$UNIT_DIR/linkone-engine.service"
rm -f "$BIN_DIR/linkone" "$BIN_DIR/linkone-engined"
rm -rf "$DATA_DIR"
[[ "${LINKONE_SKIP_SYSTEMD:-0}" != "1" ]] && systemctl --user daemon-reload || true
if [[ "${1:-}" == "--purge" ]]; then
  rm -rf "$CONF_DIR"
  echo "Removed linkONE and its paired-phone list."
else
  echo "Removed linkONE. Paired phones kept in $CONF_DIR (use --purge to delete them)."
fi
echo "The system step (udev rule) is separate:  system/install-system.sh --uninstall"
