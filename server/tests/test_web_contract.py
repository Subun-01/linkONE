"""The phone UI and the server are written in different languages. This test runs the UI's
own key list through the server's validator, so a name the server rejects (which would close
the connection) cannot ship."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from linkONE import keymap, system_actions

WEB = Path(__file__).resolve().parents[2] / "web"


@pytest.mark.skipif(shutil.which("node") is None or not (WEB / "keyboard.js").exists(),
                    reason="needs node and the web/ folder")
def test_every_on_screen_key_and_modifier_is_accepted_by_the_server():
    out = subprocess.run(
        ["node", "--input-type=module", "-e",
         "import('./keyboard.js').then(m => console.log(JSON.stringify({keys: m.allKeyNames(), mods: m.allModNames()})))"],
        cwd=WEB, capture_output=True, text=True, check=True,
    ).stdout
    ui = json.loads(out)
    assert len(ui["keys"]) > 20 and len(ui["mods"]) == 4
    for name in ui["keys"]:
        keymap.resolve_key(name, [])             # raises ProtocolError if the server would reject it
    for mod in ui["mods"]:
        keymap.resolve_key("a", [mod])           # modifiers are validated as modifiers


@pytest.mark.skipif(shutil.which("node") is None or not (WEB / "system.js").exists(),
                    reason="needs node and the web/ folder")
def test_power_buttons_match_the_servers_actions_and_hold_rules():
    out = subprocess.run(
        ["node", "--input-type=module", "-e",
         "import('./system.js').then(m => console.log(JSON.stringify({b: m.SYSTEM_BUTTONS, ms: m.HOLD_MS})))"],
        cwd=WEB, capture_output=True, text=True, check=True,
    ).stdout
    ui = json.loads(out)
    assert {b["action"] for b in ui["b"]} == set(system_actions.ACTIONS)
    assert {b["action"] for b in ui["b"] if b["hold"]} == set(system_actions.NEEDS_HOLD)
    assert ui["ms"] / 1000 > system_actions.MIN_HOLD      # the phone's hold always satisfies the server
