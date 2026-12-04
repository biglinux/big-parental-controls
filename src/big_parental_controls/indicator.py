"""Tray icon of a supervised session: it shows that parental controls are on,
and opens the rules window when clicked, at the first session and whenever the
rules change. It speaks StatusNotifierItem through Gio alone, without GTK, so
the process stays small."""

from __future__ import annotations

import os
import sys
from datetime import datetime

from gi.repository import Gio, GLib

from big_parental_controls.supervision import (
    allowed_until,
    format_clock,
    format_minutes,
    minutes_before_the_end,
    minutes_left_today,
    request_status,
    rules_seen,
)
from big_parental_controls.utils.i18n import setup_i18n

_ = setup_i18n()

ITEM_PATH = "/StatusNotifierItem"
WATCHER = "org.kde.StatusNotifierWatcher"
NOTICE_NAME = "br.com.biglinux.ParentalControls.SessionNotice"
ICON = "big-parental-controls"
REFRESH_SECONDS = 60
# Without a tray to show the icon, the session still has to show the notice.
NO_TRAY_GRACE_SECONDS = 15
# Minutes before the session ends when a desktop notification warns the child.
ENDING_WARNINGS = (5, 1)
NOTIFICATIONS = "org.freedesktop.Notifications"

ITEM_XML = """<node><interface name="org.kde.StatusNotifierItem">
<property name="Category" type="s" access="read"/>
<property name="Id" type="s" access="read"/>
<property name="Title" type="s" access="read"/>
<property name="Status" type="s" access="read"/>
<property name="WindowId" type="i" access="read"/>
<property name="IconName" type="s" access="read"/>
<property name="IconPixmap" type="a(iiay)" access="read"/>
<property name="OverlayIconName" type="s" access="read"/>
<property name="AttentionIconName" type="s" access="read"/>
<property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
<property name="ItemIsMenu" type="b" access="read"/>
<method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
<method name="ProvideXdgActivationToken"><arg type="s" direction="in"/></method>
<signal name="NewToolTip"/>
</interface></node>"""


def tooltip_lines(status: dict | None, now: datetime) -> list[str]:
    lines = []
    if status:
        # The allowed hours can end the day before the daily limit does.
        if minutes_left_today(status) is not None:
            lines.append(_("%s left today") % format_minutes(minutes_before_the_end(status)))
        until = allowed_until(status, now)
        if until is not None:
            lines.append(_("Allowed until %s") % format_clock(until))
    lines.append(_("Click to see the rules"))
    return lines


class Indicator:
    def __init__(self, loop: GLib.MainLoop) -> None:
        self._loop = loop
        self._bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self._name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self._status: dict | None = None
        self._opened_for = ""
        self._registered = False
        self._tooltip = tooltip_lines(None, datetime.now())
        self._activation_token = ""
        # The last end-of-time warning sent, and its notification to replace.
        self._warned_at: int | None = None
        self._notification_id = 0
        # One notice per session: the autostart entry and the daemon may both start one.
        Gio.bus_own_name_on_connection(
            self._bus, NOTICE_NAME, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, self._start, self._stop
        )

    def _stop(self, _bus: Gio.DBusConnection, _name: str) -> None:
        self._loop.quit()

    def _start(self, _bus: Gio.DBusConnection, _name: str) -> None:
        info = Gio.DBusNodeInfo.new_for_xml(ITEM_XML).interfaces[0]
        self._bus.register_object(ITEM_PATH, info, self._on_call, self._on_property, None)
        Gio.bus_own_name_on_connection(
            self._bus, self._name, Gio.BusNameOwnerFlags.NONE, None, None
        )
        # The panel's watcher may start after us or restart: register each time it appears.
        Gio.bus_watch_name_on_connection(
            self._bus, WATCHER, Gio.BusNameWatcherFlags.NONE, self._register, None
        )
        GLib.timeout_add_seconds(NO_TRAY_GRACE_SECONDS, self._show_without_tray)
        self._refresh()
        GLib.timeout_add_seconds(REFRESH_SECONDS, self._refresh)

    def _register(self, bus: Gio.DBusConnection, _name: str, _owner: str) -> None:
        bus.call(
            WATCHER,
            "/StatusNotifierWatcher",
            WATCHER,
            "RegisterStatusNotifierItem",
            GLib.Variant("(s)", (self._name,)),
            None,
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            self._on_registered,
        )

    def _on_registered(self, bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
        try:
            bus.call_finish(result)
        except GLib.Error as error:
            print(f"Tray registration failed: {error.message}", file=sys.stderr)
            return
        self._registered = True

    def _show_without_tray(self) -> bool:
        # A watcher can run without any panel to draw the icon; the panel has
        # had the grace period to register its host.
        self._bus.call(
            WATCHER,
            "/StatusNotifierWatcher",
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", (WATCHER, "IsStatusNotifierHostRegistered")),
            GLib.VariantType("(v)"),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            self._on_host_checked,
        )
        return GLib.SOURCE_REMOVE

    def _on_host_checked(self, bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
        try:
            (host_registered,) = bus.call_finish(result).unpack()
        except GLib.Error:
            host_registered = False
        if not (self._registered and host_registered):
            open_window()

    def _refresh(self) -> bool:
        request_status(self._on_status)
        return GLib.SOURCE_CONTINUE

    def _on_status(self, status: dict | None) -> None:
        if status is not None and not status.get("supervised"):
            self._loop.quit()
            return
        self._status = status
        tooltip = tooltip_lines(status, datetime.now())
        if tooltip != self._tooltip:
            self._tooltip = tooltip
            self._bus.emit_signal(None, ITEM_PATH, "org.kde.StatusNotifierItem", "NewToolTip", None)
        self._warn_of_ending(minutes_before_the_end(status) if status else None)
        rules_id = (status or {}).get("rules_id", "")
        unseen = rules_id and rules_id != rules_seen() and rules_id != self._opened_for
        # A window that failed to start is tried again at the next status.
        if unseen and open_window(self._take_token()):
            self._opened_for = rules_id

    def _warn_of_ending(self, ending: int | None) -> None:
        """Notify once when the session's end comes within each of
        ENDING_WARNINGS minutes; time given back meanwhile arms them again."""
        due = [mark for mark in ENDING_WARNINGS if ending is not None and ending <= mark]
        if self._warned_at is not None and (ending is None or ending > self._warned_at):
            self._warned_at = None
        if not due or self._warned_at == due[-1]:
            return
        self._warned_at = due[-1]
        hints = {
            "urgency": GLib.Variant("y", 2),
            "desktop-entry": GLib.Variant("s", "big-parental-controls"),
        }
        self._bus.call(
            NOTIFICATIONS,
            "/org/freedesktop/Notifications",
            NOTIFICATIONS,
            "Notify",
            GLib.Variant(
                "(susssasa{sv}i)",
                (
                    _("Parental Controls"),
                    self._notification_id,
                    ICON,
                    _("Your time today ends in %s") % format_minutes(ending),
                    _("Save what you are doing. After that, the computer leaves your account."),
                    [],
                    hints,
                    -1,
                ),
            ),
            GLib.VariantType("(u)"),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            self._on_notified,
        )

    def _on_notified(self, bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
        try:
            (self._notification_id,) = bus.call_finish(result).unpack()
        except GLib.Error as error:
            print(f"End-of-time notification failed: {error.message}", file=sys.stderr)
            # The next status tries again.
            self._warned_at = None

    def _take_token(self) -> str:
        token, self._activation_token = self._activation_token, ""
        return token

    def _on_property(self, _bus, _sender, _path, _iface, name: str) -> GLib.Variant | None:
        title = _("Parental controls are on")
        values = {
            "Category": GLib.Variant("s", "SystemServices"),
            "Id": GLib.Variant("s", "big-supervised-indicator"),
            "Title": GLib.Variant("s", title),
            "Status": GLib.Variant("s", "Active"),
            "WindowId": GLib.Variant("i", 0),
            "IconName": GLib.Variant("s", ICON),
            "IconPixmap": GLib.Variant("a(iiay)", []),
            "OverlayIconName": GLib.Variant("s", ""),
            "AttentionIconName": GLib.Variant("s", ""),
            "ItemIsMenu": GLib.Variant("b", False),
        }
        if name == "ToolTip":
            body = "\n".join(self._tooltip)
            return GLib.Variant("(sa(iiay)ss)", (ICON, [], title, body))
        return values.get(name)

    def _on_call(self, _bus, _sender, _path, _iface, method: str, params, invocation) -> None:
        if method == "ProvideXdgActivationToken":
            # The panel hands over a token before Activate, so the window may take focus.
            (self._activation_token,) = params.unpack()
        elif method in ("Activate", "SecondaryActivate", "ContextMenu"):
            open_window(self._take_token())
        invocation.return_value(None)


def open_window(activation_token: str = "") -> bool:
    """Start the application, which shows a supervised account its rules;
    False when it could not be started."""
    launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.NONE)
    if activation_token:
        launcher.setenv("XDG_ACTIVATION_TOKEN", activation_token, True)
    try:
        process = launcher.spawnv(["big-parental-controls"])
    except GLib.Error as error:
        print(f"Cannot open the rules window: {error.message}", file=sys.stderr)
        return False
    process.wait_async(None, None, None)
    return True


def main() -> int:
    loop = GLib.MainLoop()
    Indicator(loop)
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
