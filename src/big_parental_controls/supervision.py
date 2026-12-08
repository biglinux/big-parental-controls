"""The rules of the current supervised account, as the tray icon and the
window of a supervised session show them. Free of GTK: the tray icon runs
without it."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from datetime import datetime

from gi.repository import Gio, GLib

from big_parental_controls.daemon_client.client import BUS_NAME, MONITOR_IFACE, OBJECT_PATH
from big_parental_controls.utils.i18n import setup_i18n

_ = setup_i18n()

# The rules the child last saw in the window; the tray icon opens the window
# again when the daemon reports other rules.
_SEEN_FILE = os.path.join(GLib.get_user_state_dir(), "big-parental-controls", "rules-seen")
STATUS_TIMEOUT_MS = 10_000


def request_status(callback: Callable[[dict | None], None]) -> None:
    """Ask the daemon for the rules of the caller's account, without blocking
    the main loop; `callback` gets None when the daemon does not answer."""

    def done(bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
        try:
            (reply,) = bus.call_finish(result).unpack()
            status = json.loads(reply)
        except (GLib.Error, ValueError) as error:
            print(f"Cannot read the account's rules: {error}", file=sys.stderr)
            callback(None)
            return
        callback(status if isinstance(status, dict) else None)

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    except GLib.Error as error:
        print(f"Cannot reach the system bus: {error.message}", file=sys.stderr)
        GLib.idle_add(lambda: callback(None))
        return
    bus.call(
        BUS_NAME,
        OBJECT_PATH,
        MONITOR_IFACE,
        "GetSupervisionStatus",
        None,
        GLib.VariantType("(s)"),
        Gio.DBusCallFlags.NONE,
        STATUS_TIMEOUT_MS,
        None,
        done,
    )


def rules_seen() -> str:
    """The rules the window last showed; "" when unknown, which reopens it."""
    try:
        with open(_SEEN_FILE, encoding="utf-8") as seen:
            return seen.read().strip()
    except OSError:
        return ""


def mark_rules_seen(rules_id: str) -> None:
    try:
        os.makedirs(os.path.dirname(_SEEN_FILE), exist_ok=True)
        tmp = f"{_SEEN_FILE}.tmp"
        with open(tmp, "w", encoding="utf-8") as seen:
            seen.write(rules_id)
        os.replace(tmp, _SEEN_FILE)
    except OSError as error:
        # The window shows the rules either way; the tray may open it once more.
        print(f"Cannot record the rules as seen: {error}", file=sys.stderr)


def format_minutes(minutes: int) -> str:
    hours, mins = divmod(minutes, 60)
    if not hours:
        return _("%d min") % mins
    return _("%dh %dmin") % (hours, mins) if mins else _("%dh") % hours


def format_clock(minute_of_day: int) -> str:
    hours, mins = divmod(minute_of_day % (24 * 60), 60)
    return GLib.DateTime.new_local(2000, 1, 1, hours, mins, 0).format("%R")


def minute_of_day(now: datetime) -> int:
    return now.hour * 60 + now.minute


def minutes_left_today(status: dict) -> int | None:
    """Minutes of the daily limit still unused, or None without a limit."""
    limit = status.get("daily_limit", 0)
    if not limit:
        return None
    return max(limit - status.get("used_today", 0), 0)


def allowed_until(status: dict, now: datetime) -> int | None:
    """Minute of the day the allowed hours end, or None when they do not end
    within a day (no rule, or a rule that never ends)."""
    ends_in = status.get("allowed_ends_in")
    if ends_in is None:
        return None
    return (minute_of_day(now) + ends_in) % (24 * 60)


def minutes_before_the_end(status: dict) -> int | None:
    """Minutes until the session ends today, by the daily limit or by the
    allowed hours, whichever comes first; None when neither applies."""
    candidates = []
    left = minutes_left_today(status)
    if left is not None:
        # The daemon counts a minute at each tick and ends the session at the
        # tick that reaches the limit, which can come any second: the end is
        # a minute nearer than the minutes left.
        candidates.append(max(left - 1, 0))
    ends_in = status.get("allowed_ends_in")
    if ends_in is not None:
        candidates.append(ends_in)
    return min(candidates) if candidates else None
