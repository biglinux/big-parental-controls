"""Blocks saved on a BigLinux wrapper, moved on to the program it hands over to.

Guards: persisted data: a block saved on the wrapper alone also holds the
program in /usr/bin, and one on a wrapper link several browsers share leaves
that shared script."""

import json
import subprocess
from pathlib import Path

HELPER = (
    Path(__file__).resolve().parents[1]
    / "big-parental-controls/usr/lib/big-parental-controls/group-helper"
)


def _executable(path: Path) -> Path:
    path.parent.mkdir(exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def test_wrapper_blocks_migrated(tmp_path: Path) -> None:
    local, usr, stub = tmp_path / "local", tmp_path / "usr", tmp_path / "stub"
    for name in ("firefox", "brave", "thunar-settings"):
        _executable(usr / name)
    _executable(local / "firefox")
    _executable(local / "game")
    shared = _executable(local / "chromium-base")
    (local / "brave").symlink_to(shared)
    (local / "kpat").symlink_to(_executable(usr / "kpat"))
    _executable(usr / "qdbus")
    (local / "qdbus").symlink_to(_executable(usr / "qdbus6"))
    log = tmp_path / "setfacl.log"
    _executable(stub / "setfacl").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n')
    state_file = tmp_path / "acl-blocks.json"
    saved = {
        "kid": [str(local / n) for n in ("firefox", "brave", "game", "kpat", "qdbus")],
        "teen": [str(usr / "thunar-settings")],
    }
    state_file.write_text(json.dumps(saved))
    script = (
        'eval "$(sed -n \'/^write_state()/,/^}/p;/^migrate_wrapper_blocks()/,/^}/p\' "$1")"; '
        'ACL_STATE="$2" WRAPPER_DIR="$3" PROGRAM_DIR="$4"; PATH="$5:$PATH"; '
        "migrate_wrapper_blocks"
    )
    subprocess.run(
        [
            "bash",
            "-c",
            script,
            "bash",
            str(HELPER),
            str(state_file),
            str(local),
            str(usr),
            str(stub),
        ],
        check=True,
        timeout=30,
    )
    migrated = [local / "firefox", usr / "firefox", usr / "brave", local / "game", local / "kpat"]
    migrated += [local / "qdbus", usr / "qdbus"]
    assert json.loads(state_file.read_text()) == {
        "kid": sorted(map(str, migrated)),
        "teen": [str(usr / "thunar-settings")],
    }
    assert log.read_text().split() == ["-x", "u:kid", str(local / "brave")]
