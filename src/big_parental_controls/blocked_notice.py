"""What a blocked app's launcher runs in a supervised account: a notification
that names the app and says a parent blocked it. A pinned launcher still opens
this, on any desktop, where the app itself would fail without a word."""

from __future__ import annotations

import sys

from gi.repository import Gio, GLib

from big_parental_controls.indicator import ICON, NOTIFICATIONS
from big_parental_controls.utils.i18n import setup_i18n

_ = setup_i18n()


def main(desktop_id: str) -> int:
    # The helper wrote the blocked launcher, with the app's name, in the
    # child's own folder.
    launcher = GLib.KeyFile()
    path = f"{GLib.get_user_data_dir()}/applications/{desktop_id}"
    try:
        launcher.load_from_file(path, GLib.KeyFileFlags.NONE)
        name = launcher.get_locale_string("Desktop Entry", "Name", None)
    except GLib.Error:
        name = desktop_id.removesuffix(".desktop")
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    bus.call_sync(
        NOTIFICATIONS,
        "/org/freedesktop/Notifications",
        NOTIFICATIONS,
        "Notify",
        GLib.Variant(
            "(susssasa{sv}i)",
            (
                _("Parental Controls"),
                0,
                ICON,
                _("%s is blocked") % name,
                _("A parent blocked this app. Ask them if you need it."),
                [],
                {"desktop-entry": GLib.Variant("s", "big-parental-controls")},
                -1,
            ),
        ),
        GLib.VariantType("(u)"),
        Gio.DBusCallFlags.NONE,
        -1,
        None,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
