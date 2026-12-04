"""Which program an app's switch blocks.

Guards: regression: a launcher that starts its program through env blocks that
program, never env, which every script of the child runs."""

from unittest.mock import MagicMock

import pytest

from big_parental_controls.ui.pages.app_filter_page import _program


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
