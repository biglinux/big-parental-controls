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


def _switch_rows(widget, row_type):
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, row_type):
            yield child
        else:
            yield from _switch_rows(child, row_type)
        child = child.get_next_sibling()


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

    with_wrapper, program_only = _switch_rows(page, Adw.SwitchRow)

    with_wrapper.set_active(False)
    assert not program_only.get_active()
    program_only.set_active(True)
    assert with_wrapper.get_active()
    assert page._pending_changes == {str(wrapper): True, str(program): True}


def test_missing_program_gets_no_row() -> None:
    """A launcher whose program is not installed has nothing to block, and a
    request for its bare name would make the helper refuse the whole batch."""
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, Gtk

    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("needs a display")
    from unittest.mock import patch

    from big_parental_controls.ui.pages.app_filter_page import AppFilterPage

    app = Gio.AppInfo.create_from_commandline(
        "env A=1 not-installed-program", "Missing", Gio.AppInfoCreateFlags.NONE
    )
    with patch("big_parental_controls.ui.pages.app_filter_page.AccountsServiceWrapper"):
        page = AppFilterPage()
    page._fill_apps([app], None, [], {"not-installed-program": ["not-installed-program"]})
    assert list(_switch_rows(page, Adw.SwitchRow)) == []


@pytest.mark.parametrize("launcher", [True, False])
def test_saved_wrapper_link_joins_its_program_row(tmp_path, launcher: bool) -> None:
    """A block saved on a link to a shared wrapper, before blocks left such
    links out, shows on its program's row and is lifted with it, also on the
    row of a blocked program no launcher shows, listed before the link."""
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, Gtk

    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("needs a display")
    from unittest.mock import patch

    from big_parental_controls.ui.pages.app_filter_page import AppFilterPage

    program = tmp_path / "bin" / "brave"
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
    saved = [str(link)] if launcher else [str(program), str(link)]
    page._fill_apps([app] if launcher else [], None, saved, files_of)

    (row,) = _switch_rows(page, Adw.SwitchRow)
    assert not row.get_active()
    row.set_active(True)
    assert page._pending_changes == {str(program): True, str(link): True}
    # Blocked again, the link is left as saved and never requested again:
    # blocking it would block its wrapper.
    row.set_active(False)
    assert page._pending_changes == {str(program): False}
