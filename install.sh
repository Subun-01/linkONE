#!/usr/bin/env bash
# Install linkONE for the current user. No sudo, no root: everything lands under ~/.local
# and ~/.config. (The one root step, /dev/uinput access, is system/install-system.sh.)
#
#   ./install.sh                 build, install, enable and start the services
#   LINKONE_SKIP_SYSTEMD=1 ./install.sh   install files only (used by the tests)
set -euo pipefail

if [[ $EUID -eq 0 ]]; then
  echo "Do not run this as root. linkONE is deliberately a normal-user service." >&2
  exit 1
fi

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/linkone"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
VENV="$DATA_DIR/venv"
SKIP_SYSTEMD="${LINKONE_SKIP_SYSTEMD:-0}"

say() { printf '\n==> %s\n' "$*"; }
need() { command -v "$1" >/dev/null 2>&1 || { echo "Missing '$1'. Install it with:  $2" >&2; exit 1; }; }

say "Checking tools"
need g++ "sudo apt install build-essential"
need make "sudo apt install build-essential"
need python3 "sudo apt install python3"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
  || { echo "Python 3.11 or newer is required." >&2; exit 1; }
python3 -c 'import venv, ensurepip' 2>/dev/null \
  || { echo "Missing the venv module. Install it with:  sudo apt install python3-venv" >&2; exit 1; }

say "Building the engine (C++)"
make -C "$REPO/engine" >/dev/null
mkdir -p "$BIN_DIR" "$DATA_DIR" "$UNIT_DIR"
# Copy to a temp name, then rename: replacing a running binary in place fails ("text file busy").
install -m 755 "$REPO/engine/engined" "$BIN_DIR/.linkone-engined.new"
mv -f "$BIN_DIR/.linkone-engined.new" "$BIN_DIR/linkone-engined"

say "Installing the server (Python venv, pip needs internet once)"
[[ -x "$VENV/bin/python" ]] || python3 -m venv "$VENV"
"$VENV/bin/pip" install --quiet --upgrade pip
"$VENV/bin/pip" install --quiet --upgrade "$REPO/server"
ln -sf "$VENV/bin/linkone" "$BIN_DIR/linkone"

say "Installing the phone web app"
rm -rf "$DATA_DIR/web.new" && mkdir "$DATA_DIR/web.new"
# Only what the phone needs (no tests, no package.json).
cp "$REPO"/web/*.html "$REPO"/web/*.js "$REPO"/web/*.css "$DATA_DIR/web.new/"
rm -rf "$DATA_DIR/web.old"
[[ -d "$DATA_DIR/web" ]] && mv "$DATA_DIR/web" "$DATA_DIR/web.old"
mv "$DATA_DIR/web.new" "$DATA_DIR/web"
rm -rf "$DATA_DIR/web.old"

say "Installing systemd user services"
for unit in linkone-engine linkone-server; do
  sed -e "s#@BIN_DIR@#$BIN_DIR#g" -e "s#@VENV_BIN@#$VENV/bin#g" -e "s#@DATA_DIR@#$DATA_DIR#g" \
    "$REPO/system/$unit.service" > "$UNIT_DIR/$unit.service"
done

if [[ "$SKIP_SYSTEMD" == "1" ]]; then
  echo "(LINKONE_SKIP_SYSTEMD=1: not touching systemd)"
else
  systemctl --user daemon-reload
  systemctl --user enable linkone-engine.service linkone-server.service >/dev/null 2>&1
  systemctl --user restart linkone-engine.service linkone-server.service
  sleep 2
fi

say "Result"
if [[ ! -w /dev/uinput ]]; then
  echo "! /dev/uinput is not writable by you yet. Run once:   $REPO/system/install-system.sh"
  echo "  then log out and back in."
fi
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) echo "! $BIN_DIR is not on your PATH. Log out/in, or run: export PATH=\"\$HOME/.local/bin:\$PATH\"" ;; esac
if [[ "$SKIP_SYSTEMD" != "1" ]]; then
  "$BIN_DIR/linkone" status || true
fi
cat <<MSG

Done. Next:
  linkone pair      show a PIN and QR code, then scan it with your phone
  linkone doctor    if anything does not work
  journalctl --user -u linkone-server -f      live server log
MSG
