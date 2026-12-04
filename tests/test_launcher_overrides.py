"""Which launchers the helper removes when supervision ends.

Guards: persisted data: the menu overrides the helper wrote go, also after a
desktop script added actions to them, and a launcher of the account's own stays."""

import os
import subprocess
from pathlib import Path

import pytest

HELPER = (
    Path(__file__).resolve().parents[1]
    / "big-parental-controls/usr/lib/big-parental-controls/group-helper"
)

OURS = "[Desktop Entry]\nNoDisplay=true\n"
# BigLinux's session script adds GPU actions to every launcher in the folder.
OURS_WITH_ACTIONS = (
    "[Desktop Entry]\nNoDisplay=true\n\nActions=SoftwareRender;\n\n"
    "[Desktop Action SoftwareRender]\nName=Software Render\nExec=SoftwareRender \n"
)
OURS_WITH_COMMENT = "# hidden by parental controls\n[Desktop Entry]\nNoDisplay=true\n"
OWN_HIDDEN = "[Desktop Entry]\nType=Application\nName=Game\nExec=game\nNoDisplay=true\n"
OWN_SHOWN = "[Desktop Entry]\nType=Application\nName=Notes\nExec=notes\n"


def _remove_overrides(apps: Path) -> int:
    # as_user and own_apps_dir switch to the account's user; the test runs as one already.
    script = (
        "as_user() { \"${@:2}\"; }; own_apps_dir() { :; }; "
        "eval \"$(sed -n '/^remove_launcher_overrides()/,/^}/p' \"$1\")\"; "
        'remove_launcher_overrides nobody "$2"'
    )
    return subprocess.run(
        ["bash", "-c", script, "bash", str(HELPER), str(apps)], check=False, timeout=30
    ).returncode


@pytest.mark.parametrize(
    ("content", "removed"),
    [
        (OURS, True),
        (OURS_WITH_ACTIONS, True),
        (OURS_WITH_COMMENT, True),
        (OWN_HIDDEN, False),
        (OWN_SHOWN, False),
    ],
)
def test_only_overrides_removed(tmp_path: Path, content: str, removed: bool) -> None:
    launcher = tmp_path / "app.desktop"
    launcher.write_text(content)
    assert _remove_overrides(tmp_path) == 0
    assert launcher.exists() is not removed


def test_link_kept(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text(OURS)
    (tmp_path / "link.desktop").symlink_to(target)
    assert _remove_overrides(tmp_path) == 0
    assert (tmp_path / "link.desktop").is_symlink()


def _launchers_of(apps: Path, program: str) -> list[str]:
    script = (
        "eval \"$(sed -n '/^launchers_of()/,/^}/p' \"$1\")\"; "
        'APPLICATION_DIRS=("$2"); launchers_of "$3"'
    )
    out = subprocess.run(
        ["bash", "-c", script, "bash", str(HELPER), str(apps), program],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return sorted(out.stdout.split())


def test_launchers_of_program(tmp_path: Path) -> None:
    """Guards: regression: a blocked program hides the launchers that start it,
    not every launcher whose command line contains its name."""
    launchers = {
        "kpat.desktop": "[Desktop Entry]\nExec=kpat %U\n",
        "full-path.desktop": "[Desktop Entry]\nExec=/usr/bin/ssh host\n",
        "quoted.desktop": '[Desktop Entry]\nExec="/usr/bin/ssh" -X host\n',
        "askpass.desktop": "[Desktop Entry]\nExec=ksshaskpass\n",
        "action.desktop": (
            "[Desktop Entry]\nExec=konsole\nActions=Remote;\n\n"
            "[Desktop Action Remote]\nExec=ssh host\n"
        ),
        "no-exec.desktop": "[Desktop Entry]\nName=Link\n",
        "env.desktop": "[Desktop Entry]\nExec=env -u LANG UBUNTU_MENUPROXY=0 kpat %F\n",
        "env-long.desktop": "[Desktop Entry]\nExec=env --unset LANG --chdir /tmp kpat\n",
        "spaced.desktop": '[Desktop Entry]\nExec=env "/opt/my games/kpat" -x\n',
        "escaped.desktop": '[Desktop Entry]\nExec="/opt/a \\\\"b\\\\"/kpat"\n',
    }
    for name, content in launchers.items():
        (tmp_path / name).write_text(content)
    # Opening a FIFO without a writer blocks: it must be skipped, not read.
    os.mkfifo(tmp_path / "hidden.desktop")
    (tmp_path / "kde").mkdir()
    (tmp_path / "kde" / "remote.desktop").write_text("[Desktop Entry]\nExec=ssh host\n")
    (tmp_path / "linked.desktop").symlink_to(tmp_path / "kpat.desktop")
    assert _launchers_of(tmp_path, "/usr/bin/ssh") == [
        "full-path.desktop",
        "kde-remote.desktop",
        "quoted.desktop",
    ]
    assert _launchers_of(tmp_path, "/usr/sbin/kpat") == [
        "env-long.desktop",
        "env.desktop",
        "escaped.desktop",
        "kpat.desktop",
        "linked.desktop",
        "spaced.desktop",
    ]
    assert _launchers_of(tmp_path, "/usr/bin/env") == []
