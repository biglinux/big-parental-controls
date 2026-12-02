"""D-Bus client for the big-parental-daemon system service.

Communicates with `br.com.biglinux.ParentalMonitor1` on the system bus.
All D-Bus calls run in a thread to avoid blocking the GTK main loop.
"""

from __future__ import annotations

import json

from gi.repository import Gio, GLib

BUS_NAME = "br.com.biglinux.ParentalDaemon"
OBJECT_PATH = "/br/com/biglinux/ParentalDaemon"
MONITOR_IFACE = "br.com.biglinux.ParentalMonitor1"
AGE_IFACE = "br.com.biglinux.AgeSignal1"


def _reply(
    interface: str, method: str, args: GLib.Variant | None = None, timeout_ms: int = 10_000
) -> tuple:
    """Call a daemon method from this process, so the daemon sees the polkit
    authorization the window holds. Raises GLib.Error when the call fails."""
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    reply = bus.call_sync(
        BUS_NAME, OBJECT_PATH, interface, method, args, None, Gio.DBusCallFlags.NONE, timeout_ms
    )
    return reply.unpack()


def _answer(
    interface: str, method: str, args: GLib.Variant | None = None, timeout_ms: int = 10_000
) -> tuple | None:
    """`_reply`, or None when the daemon does not answer. Raises
    PermissionError when it refuses this process."""
    try:
        return _reply(interface, method, args, timeout_ms)
    except GLib.Error as error:
        if Gio.DBusError.get_remote_error(error) == "org.freedesktop.DBus.Error.AccessDenied":
            raise PermissionError(error.message) from error
        return None


def _call(interface: str, method: str, args: GLib.Variant | None = None) -> tuple | None:
    """`_reply`, or None when the call fails."""
    try:
        return _reply(interface, method, args)
    except GLib.Error:
        return None


def _json(reply: tuple | None, default: object) -> object:
    """The JSON document a method returns as its one string."""
    if reply is None:
        return default
    try:
        return json.loads(reply[0])
    except json.JSONDecodeError:
        return default


class DaemonClient:
    """Client for big-parental-daemon D-Bus interfaces."""

    def enable_user(self, username: str, uid: int, notice: str) -> bool:
        """Turn monitoring on, recording that the notice of version `notice`
        was accepted. The daemon asks for the administrator password first, so
        the call waits for the person. Raises PermissionError when it was not
        given."""
        args = GLib.Variant("(sus)", (username, uid, notice))
        reply = _answer(MONITOR_IFACE, "EnableUser", args, timeout_ms=GLib.MAXINT32)
        return reply is not None and reply[0]

    def disable_user(self, username: str) -> bool:
        """Turn monitoring off. Raises PermissionError when the caller is not
        an administrator, which may take the person's password."""
        args = GLib.Variant("(s)", (username,))
        reply = _answer(MONITOR_IFACE, "DisableUser", args, timeout_ms=GLib.MAXINT32)
        return reply is not None and reply[0]

    def get_monitored_users(self) -> list[str]:
        """Get list of currently monitored usernames."""
        reply = _call(MONITOR_IFACE, "GetMonitoredUsers")
        return list(reply[0]) if reply else []

    def get_day_app_usage(self, username: str, date_str: str) -> list[dict]:
        """Minutes per program on a day (YYYY-MM-DD), most used first. The
        daemon asks for the administrator password once polkit's answer for the
        window expired; raises PermissionError when it was not given."""
        args = GLib.Variant("(ss)", (username, date_str))
        reply = _answer(MONITOR_IFACE, "GetDayAppUsage", args, timeout_ms=GLib.MAXINT32)
        return _json(reply, [])

    def get_age_group(self, uid: int) -> str | None:
        """The age range apps receive for `uid`; None when the daemon does not
        answer. Raises PermissionError when it refuses this process."""
        reply = _answer(AGE_IFACE, "GetAgeGroup", GLib.Variant("(u)", (uid,)))
        return reply[0] if reply else None
