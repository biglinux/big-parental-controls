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


def test_rows_sharing_a_file_switch_together(tmp_path) -> None:
    """Two launchers whose programs share a file (a wrapper and the program it
    hands over to) are one block, so their rows switch together."""
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, Gtk

    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("needs a display")
    from unittest.mock import patch

    from big_parental_controls.ui.pages.app_filter_page import AppFilterPage

    wrapper = tmp_path / "local" / "firefox"
    program = tmp_path / "usr" / "firefox"
    for path in (wrapper, program):
        path.parent.mkdir()
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
    apps = [
        Gio.AppInfo.create_from_commandline(str(wrapper), "Firefox", Gio.AppInfoCreateFlags.NONE),
        Gio.AppInfo.create_from_commandline(str(program), "Firefox", Gio.AppInfoCreateFlags.NONE),
    ]
    files_of = {str(wrapper): [str(wrapper), str(program)], str(program): [str(program)]}
    with patch("big_parental_controls.ui.pages.app_filter_page.AccountsServiceWrapper"):
        page = AppFilterPage()
    page._fill_apps(apps, None, [], files_of)

    def switch_rows(widget):
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, Adw.SwitchRow):
                yield child
            else:
                yield from switch_rows(child)
            child = child.get_next_sibling()

    with_wrapper, program_only = switch_rows(page)

    with_wrapper.set_active(False)
    assert not program_only.get_active()
    program_only.set_active(True)
    assert with_wrapper.get_active()
    assert page._pending_changes == {str(wrapper): True, str(program): True}


def test_saved_wrapper_link_joins_its_program_row(tmp_path) -> None:
    """A block saved on a link to a shared wrapper, before blocks left such
    links out, shows on its program's row and is lifted with it."""
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, Gtk

    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("needs a display")
    from unittest.mock import patch

    from big_parental_controls.ui.pages.app_filter_page import AppFilterPage

    program = tmp_path / "usr" / "brave"
    base = tmp_path / "local" / "chromium-base"
    for path in (program, base):
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
    link = tmp_path / "local" / "brave"
    link.symlink_to(base)
    app = Gio.AppInfo.create_from_commandline(str(program), "Brave", Gio.AppInfoCreateFlags.NONE)
    files_of = {str(program): [str(program)], str(link): [str(program)]}
    with patch("big_parental_controls.ui.pages.app_filter_page.AccountsServiceWrapper"):
        page = AppFilterPage()
    page._fill_apps([app], None, [str(link)], files_of)

    def switch_rows(widget):
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, Adw.SwitchRow):
                yield child
            else:
                yield from switch_rows(child)
            child = child.get_next_sibling()

    (row,) = switch_rows(page)
    assert not row.get_active()
    row.set_active(True)
    assert page._pending_changes == {str(program): True, str(link): True}
    # Blocked again, the link stays lifted: blocking it would block its wrapper.
    row.set_active(False)
    assert page._pending_changes == {str(program): False}
