"""Which program an app's switch blocks.

Guards: regression: a launcher that starts its program through env blocks that
program, never env, which every script of the child runs."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from big_parental_controls.ui.pages import app_filter_page
from big_parental_controls.ui.pages.app_filter_page import _program, _program_files


@pytest.mark.parametrize(
    ("executable", "command_line", "program"),
    [
        ("audacity", "audacity %F", "audacity"),
        ("env", "env UBUNTU_MENUPROXY=0 audacity %F", "audacity"),
        ("/usr/bin/env", '/usr/bin/env -u LANG FOO=1 "/opt/a b/prog" --x', "/opt/a b/prog"),
        ("env", "env", "env"),
        ("env", "env 'unterminated", "env"),
    ],
)
def test_program_behind_env(executable: str, command_line: str, program: str) -> None:
    app_info = MagicMock()
    app_info.get_executable.return_value = executable
    app_info.get_commandline.return_value = command_line
    assert _program(app_info) == program


def _executable(folder: Path, name: str) -> Path:
    folder.mkdir(exist_ok=True)
    (folder / name).write_text("#!/bin/sh\n")
    (folder / name).chmod(0o755)
    return folder / name


def test_program_files_wrappers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Guards: security refusal: a bare name blocks the file the launcher runs
    and the distribution's program a BigLinux wrapper hands over to, never the
    wrapper several browser names share."""
    local, usr = tmp_path / "local", tmp_path / "usr"
    firefox = [_executable(usr, "firefox"), _executable(local, "firefox")]
    brave = _executable(usr, "brave")
    (local / "brave").symlink_to(_executable(local, "chromium-base"))
    qdbus = _executable(usr, "qdbus")
    (local / "qdbus").symlink_to(_executable(usr, "qdbus6"))
    game = _executable(local, "game")
    _executable(usr, "kate")
    (tmp_path / "sbin").symlink_to(usr)
    monkeypatch.setattr(app_filter_page, "PROGRAM_DIR", str(usr))
    monkeypatch.setattr(app_filter_page, "WRAPPER_DIR", str(local))
    monkeypatch.setenv("PATH", f"{local}:{tmp_path / 'sbin'}:{usr}")
    assert _program_files("firefox") == list(map(str, firefox))
    assert _program_files("brave") == [str(brave)]
    assert _program_files("qdbus") == [str(qdbus), str(local / "qdbus")]
    assert _program_files("game") == [str(game)]
    assert _program_files("kate") == [str(tmp_path / "sbin" / "kate")]
    assert _program_files("/opt/app/run") == ["/opt/app/run"]
    assert _program_files("missing") == ["missing"]
