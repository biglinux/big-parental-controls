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


def _call(interface: str, method: str, args: GLib.Variant | None = None) -> tuple | None:
    """Call a daemon method from this process, so the daemon sees the polkit
    authorization the window holds; None when the call fails."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
        reply = bus.call_sync(
            BUS_NAME, OBJECT_PATH, interface, method, args, None, Gio.DBusCallFlags.NONE, 10_000
        )
    except GLib.Error:
        return None
    return reply.unpack()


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

    def is_available(self) -> bool:
        """Check if the daemon is running on the system bus."""
        reply = _call(
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", (MONITOR_IFACE, "Version")),
        )
        return reply is not None

    def get_age_range(self) -> str:
        """Get age range of the calling user."""
        reply = _call(AGE_IFACE, "GetAgeRange")
        return reply[0] if reply else "adult"

    def is_minor(self) -> bool:
        """Check if the calling user is supervised."""
        reply = _call(AGE_IFACE, "IsMinor")
        return reply is not None and reply[0]

    def enable_user(self, username: str, uid: int) -> bool:
        """Enable monitoring for a supervised user."""
        reply = _call(MONITOR_IFACE, "EnableUser", GLib.Variant("(su)", (username, uid)))
        return reply is not None and reply[0]

    def disable_user(self, username: str) -> bool:
        """Disable monitoring for a user."""
        reply = _call(MONITOR_IFACE, "DisableUser", GLib.Variant("(s)", (username,)))
        return reply is not None and reply[0]

    def get_monitored_users(self) -> list[str]:
        """Get list of currently monitored usernames."""
        reply = _call(MONITOR_IFACE, "GetMonitoredUsers")
        return list(reply[0]) if reply else []

    def get_app_usage(self, username: str, days: int = 7) -> list[dict]:
        """Get app usage summary. Returns list of {app, display_name, minutes}."""
        reply = _call(MONITOR_IFACE, "GetAppUsage", GLib.Variant("(su)", (username, days)))
        return _json(reply, [])

    def get_daily_totals(self, username: str, days: int = 7) -> dict[str, int]:
        """Get daily usage totals. Returns {date: minutes}."""
        reply = _call(MONITOR_IFACE, "GetDailyTotals", GLib.Variant("(su)", (username, days)))
        return _json(reply, {})

    def get_hourly_distribution(self, username: str, days: int = 7) -> list[int]:
        """Get 24-slot hourly distribution."""
        reply = _call(
            MONITOR_IFACE, "GetHourlyDistribution", GLib.Variant("(su)", (username, days))
        )
        result = _json(reply, [0] * 24)
        if len(result) != 24:
            return [0] * 24
        return result

    def get_day_app_usage(self, username: str, date_str: str) -> list[dict]:
        """Minutes per program on a day (YYYY-MM-DD), most used first."""
        reply = _call(MONITOR_IFACE, "GetDayAppUsage", GLib.Variant("(ss)", (username, date_str)))
        return _json(reply, [])

    def get_age_group(self, uid: int) -> str | None:
        """The age range apps receive for `uid`; None when the daemon does not answer."""
        reply = _call(AGE_IFACE, "GetAgeGroup", GLib.Variant("(u)", (uid,)))
        return reply[0] if reply else None
