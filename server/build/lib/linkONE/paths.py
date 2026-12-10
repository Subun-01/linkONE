"""Where linkONE keeps its files. One place, so the server, CLI and installer agree."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

APP = "linkone"
LEGACY_APP = "phone-remote"   # name used before Unit 6; the config dir is migrated once
DEFAULT_PORT = 8765


def runtime_dir() -> Path:
    """Per-login tmpfs directory (/run/user/<uid>/linkone). Sockets live here, never on disk."""
    return Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / APP


def engine_socket() -> str:
    return str(runtime_dir() / "engine.sock")


def control_socket() -> str:
    return str(runtime_dir() / "control.sock")


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"))


def state_dir() -> Path:
    """Paired-device list. Migrates ~/.config/phone-remote -> ~/.config/linkone on first use,
    so a phone paired before the rename keeps working."""
    new = config_home() / APP
    old = config_home() / LEGACY_APP
    if not new.exists() and old.is_dir():
        shutil.move(str(old), str(new))
    return new


def web_root() -> Path:
    """The phone UI: $LINKONE_WEB_ROOT, else the repo checkout, else the installed copy."""
    env = os.environ.get("LINKONE_WEB_ROOT")
    if env:
        return Path(env)
    repo = Path(__file__).resolve().parents[2] / "web"
    if (repo / "index.html").is_file():
        return repo
    data = Path(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"))
    return data / APP / "web"
