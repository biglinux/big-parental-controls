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


def _refusal(error: GLib.Error) -> PermissionError | None:
    """A PermissionError for the daemon's refusal of this process."""
    if Gio.DBusError.get_remote_error(error) == "org.freedesktop.DBus.Error.AccessDenied":
        return PermissionError(error.message)
    return None


def _answer(
    interface: str, method: str, args: GLib.Variant | None = None, timeout_ms: int = 10_000
) -> tuple | None:
    """`_reply`, or None when the daemon does not answer. Raises
    PermissionError when it refuses this process."""
    try:
        return _reply(interface, method, args, timeout_ms)
    except GLib.Error as error:
        if refusal := _refusal(error):
            raise refusal from error
        return None


def _call(interface: str, method: str, args: GLib.Variant | None = None) -> tuple | None:
    """`_reply`, or None when the call fails."""
    try:
        return _reply(interface, method, args)
    except GLib.Error:
        return None


def _command(interface: str, method: str, args: GLib.Variant) -> bool:
    """A daemon method that changes something, which may wait for the person to
    give the administrator password: its answer, or False when the daemon did
    not answer. Raises PermissionError when the daemon refuses this process and
    RuntimeError when it rejects the request."""
    try:
        return _reply(interface, method, args, timeout_ms=GLib.MAXINT32)[0]
    except GLib.Error as error:
        if refusal := _refusal(error):
            raise refusal from error
        if Gio.DBusError.get_remote_error(error):
            raise RuntimeError(error.message) from error
        return False


class DaemonClient:
    """Client for big-parental-daemon D-Bus interfaces."""

    def enable_user(self, username: str, uid: int, notice: str) -> bool:
        """Turn monitoring on, recording that the notice of version `notice`
        was accepted. The daemon asks for the administrator password first, so
        the call waits for the person; see `_command`."""
        return _command(MONITOR_IFACE, "EnableUser", GLib.Variant("(sus)", (username, uid, notice)))

    def disable_user(self, username: str) -> bool:
        """Turn monitoring off, which may take the person's password; see
        `_command`."""
        return _command(MONITOR_IFACE, "DisableUser", GLib.Variant("(s)", (username,)))

    def get_monitored_users(self) -> list[str] | None:
        """The accounts whose program use is tracked; None when the daemon
        does not answer, which must not read as nobody tracked."""
        reply = _call(MONITOR_IFACE, "GetMonitoredUsers")
        return list(reply[0]) if reply else None

    def get_day_app_usage(self, username: str, date_str: str) -> list[dict]:
        """Minutes per program on a day (YYYY-MM-DD), most used first. The
        daemon asks for the administrator password once polkit's answer for the
        window expired; raises PermissionError when it was not given, and
        GLib.Error when the daemon did not answer and ValueError when its answer
        is not the JSON list it sends, so neither is read as a day without use."""
        args = GLib.Variant("(ss)", (username, date_str))
        try:
            reply = _reply(MONITOR_IFACE, "GetDayAppUsage", args, timeout_ms=GLib.MAXINT32)
        except GLib.Error as error:
            if refusal := _refusal(error):
                raise refusal from error
            raise
        usage = json.loads(reply[0])
        if not isinstance(usage, list) or not all(
            isinstance(item, dict)
            and isinstance(item.get("app"), str)
            and isinstance(item.get("minutes"), int)
            for item in usage
        ):
            raise ValueError("the program-use answer is not a list of programs")
        return usage

    def get_age_group(self, uid: int) -> str | None:
        """The age range apps receive for `uid`; None when the daemon does not
        answer. Raises PermissionError when it refuses this process."""
        reply = _answer(AGE_IFACE, "GetAgeGroup", GLib.Variant("(u)", (uid,)))
        return reply[0] if reply else None
