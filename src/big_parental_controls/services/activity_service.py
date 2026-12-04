"""Activity data collection — aggregates usage data from system sources.

Sources:
- `last` command: session history (login/logout) from wtmp
- The daemon: minutes per program, from its root-only activity folder
"""

from __future__ import annotations

import itertools
import os
import shlex
import subprocess
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio

from big_parental_controls.daemon_client.client import DaemonClient

if TYPE_CHECKING:
    pass


@dataclass(frozen=True, slots=True)
class SessionEntry:
    """Single login session for a user."""

    start: datetime
    end: datetime | None
    duration_minutes: int
    tty: str
    session_type: str = ""  # wayland, x11, tty


@dataclass(frozen=True, slots=True)
class DailyUsage:
    """Total usage for a single day."""

    date: str  # YYYY-MM-DD
    minutes: int


@dataclass(frozen=True, slots=True)
class AppUsageEntry:
    """Usage summary for a single application."""

    app: str
    display_name: str
    minutes: int


@dataclass(slots=True)
class ActivitySummary:
    """Aggregated activity data for a user."""

    username: str
    sessions: list[SessionEntry] = field(default_factory=list)
    daily_totals: dict[str, int] = field(default_factory=dict)  # date -> minutes
    hourly_distribution: list[int] = field(default_factory=lambda: [0] * 24)


# The kernel keeps 15 bytes of a process name; the daemon reports that.
_COMM_LENGTH = 15


# A launcher or interpreter process may run any program, so it names none.
_LAUNCHERS = frozenset(
    {"sh", "bash", "flatpak", "xdg-open", "gio", "python", "python3", "perl", "gjs", "java"}
)


def _menu_names() -> dict[str, str]:
    """Process names of the installed programs, mapped to their menu names. An
    executable behind several menu entries names none of them."""
    names: dict[str, str] = {}
    shared: set[str] = set()
    for app in Gio.AppInfo.get_all():
        if not app.should_show():
            continue
        try:
            argv = shlex.split(app.get_commandline() or "")
        except ValueError:
            continue
        # "env VAR=value program" starts the program after the assignments; an
        # env option may take an operand, so a command line with one names none.
        if argv and os.path.basename(argv[0]) == "env":
            argv = list(itertools.dropwhile(lambda arg: "=" in arg, argv[1:]))
        if not argv or argv[0].startswith("-"):
            continue
        process = os.path.basename(argv[0])[:_COMM_LENGTH]
        if process in _LAUNCHERS:
            continue
        if names.setdefault(process, app.get_name()) != app.get_name():
            shared.add(process)
    for process in shared:
        del names[process]
    return names


def _full_minutes(origin: datetime, moment: datetime) -> int:
    """Whole minutes from `origin` to `moment`. Counting a session's parts this
    way from its start makes them add up to its duration."""
    return int((moment - origin).total_seconds() // 60)


class ActivityService:
    """Collect and aggregate usage data for supervised users.

    Uses `last` to parse wtmp session data and reads daemon snapshot
    files for per-application usage tracking.
    """

    def get_session_history(self, username: str, days: int = 7) -> list[SessionEntry]:
        """Return login sessions from wtmp for the given user."""
        return self._parse_last_output(username, days)

    def get_daily_usage(self, username: str, days: int = 30) -> dict[str, int]:
        """Return daily usage in minutes: {'2026-03-17': 145, ...}."""
        sessions = self._parse_last_output(username, days)
        return self._aggregate_daily(sessions, days)

    def get_hourly_distribution(self, username: str, days: int = 7) -> list[int]:
        """Return 24-element list with total minutes per hour slot."""
        sessions = self._parse_last_output(username, days)
        return self._aggregate_hourly(sessions)

    def get_summary(self, username: str, days: int = 7) -> ActivitySummary:
        """Return full activity summary for a user."""
        sessions = self._parse_last_output(username, days)
        merged = self._merge_overlapping(sessions)
        return ActivitySummary(
            username=username,
            sessions=merged,
            daily_totals=self._aggregate_daily(merged, days),
            hourly_distribution=self._aggregate_hourly(merged),
        )

    def get_daily_hourly(self, username: str, date_str: str) -> list[int]:
        """Return 24-element list with minutes per hour for a specific date.

        Args:
            username: User to query.
            date_str: Date in YYYY-MM-DD format.
        """
        return self._aggregate_hourly(self.get_day_sessions(username, date_str))

    def get_day_sessions(self, username: str, date_str: str) -> list[SessionEntry]:
        """Return merged sessions for a specific date, each cut to the part
        that ran on that day, as the daily totals count them."""
        sessions = self._parse_last_output(username, days=30)
        return self._sessions_on(self._merge_overlapping(sessions), date_str)

    # ── App usage, from the daemon (the activity folder is root-only) ──

    def get_day_app_usage(self, username: str, date_str: str) -> list[AppUsageEntry]:
        """Minutes per program on one day, most used first. Only programs with a
        menu entry count: the rest (session services, shells) mean nothing to a
        parent, and the menu gives the name the parent knows. Raises
        PermissionError when the administrator password is not given."""
        names = _menu_names()
        minutes: dict[str, int] = {}
        for item in DaemonClient().get_day_app_usage(username, date_str):
            name = names.get(item["app"])
            if name:
                minutes[name] = max(minutes.get(name, 0), item["minutes"])
        return [
            AppUsageEntry(app=name, display_name=name, minutes=total)
            for name, total in sorted(minutes.items(), key=lambda pair: -pair[1])
        ]

    # ── Internal parsers ──────────────────────────────────────────

    def _parse_last_output(self, username: str, days: int) -> list[SessionEntry]:
        """Parse `last` command output for session history.

        `last` reads /var/log/wtmp directly — no sudo needed.
        """
        since_dt = datetime.now() - timedelta(days=days)
        since_str = since_dt.strftime("%Y-%m-%dT%H:%M:%S")

        try:
            result = subprocess.run(
                [
                    "last",
                    # Full user names: by default last cuts them to 8 characters.
                    "-w",
                    "-n",
                    "10000",
                    username,
                    "--time-format",
                    "iso",
                    "--since",
                    since_str,
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return []

        if result.returncode != 0:
            return []

        sessions: list[SessionEntry] = []
        for line in result.stdout.splitlines():
            entry = self._parse_last_line(line, username)
            if entry:
                sessions.append(entry)

        return sessions

    def _parse_last_line(self, line: str, username: str) -> SessionEntry | None:
        """Parse a single line from `last --time-format iso`.

        Example lines:
          rafael   tty5   2026-03-17T03:58:54-03:00 - 2026-03-17T04:09:59-03:00  (00:11)
          bruno    pts/0  :0  2026-03-17T17:56:39-03:00   still logged in
          bruno    tty2        2026-03-17T04:27:09-03:00 - crash  (02:05)
        """
        if not line.startswith(username):
            return None

        # Skip reboot/shutdown lines
        if line.startswith("reboot") or line.startswith("wtmp"):
            return None

        parts = line.split()
        if len(parts) < 3:
            return None
        # The login process went without a logout record: last knows neither
        # its end nor its length.
        if "no logout" in line:
            return None

        tty = parts[1]
        session_type = self._infer_session_type(tty, parts)

        # Find the ISO timestamp (starts with a year like 2026-)
        timestamps = [p for p in parts if self._looks_like_iso(p)]
        if not timestamps:
            return None

        start_dt = self._parse_iso(timestamps[0])
        if start_dt is None:
            return None

        end_dt: datetime | None = None
        still_logged_in = "still logged in" in line or "still running" in line

        if len(timestamps) >= 2 and not still_logged_in:
            end_dt = self._parse_iso(timestamps[1])

        # Compute duration from parenthesized value or from timestamps
        duration = self._extract_duration_from_line(line)
        if duration == 0 and end_dt and start_dt:
            delta = end_dt - start_dt
            duration = max(0, int(delta.total_seconds() / 60))
        elif duration == 0 and still_logged_in:
            delta = datetime.now().astimezone() - start_dt
            duration = max(0, int(delta.total_seconds() / 60))

        # A session that ended with the system ("down", "crash") has no end
        # time: it ended after its duration, not now.
        if end_dt is None and not still_logged_in:
            end_dt = start_dt + timedelta(minutes=duration)

        return SessionEntry(
            start=start_dt,
            end=end_dt,
            duration_minutes=duration,
            tty=tty,
            session_type=session_type,
        )

    @staticmethod
    def _looks_like_iso(s: str) -> bool:
        """Quick check if a string looks like an ISO datetime."""
        return len(s) > 18 and s[4] == "-" and s[7] == "-" and "T" in s

    @staticmethod
    def _parse_iso(s: str) -> datetime | None:
        """Parse ISO 8601 datetime string."""
        try:
            return datetime.fromisoformat(s)
        except ValueError:
            return None

    @staticmethod
    def _extract_duration_from_line(line: str) -> int:
        """Extract duration in minutes from parenthesized (HH:MM) at end of line."""
        # Look for pattern like (00:11) or (2+03:45)
        import re

        m = re.search(r"\((?:(\d+)\+)?(\d+):(\d+)\)\s*$", line)
        if not m:
            return 0
        days_part = int(m.group(1)) if m.group(1) else 0
        hours = int(m.group(2))
        minutes = int(m.group(3))
        return days_part * 1440 + hours * 60 + minutes

    @staticmethod
    def _infer_session_type(tty: str, parts: list[str]) -> str:
        """Infer session type from tty and context.

        On modern Wayland systems (SDDM/GDM), graphical sessions run
        on ttyN (e.g. tty2). We detect this by checking for a display
        manager or by the presence of a seat via loginctl.
        """
        if tty.startswith("pts/"):
            # pts with local display → graphical terminal inside desktop
            if len(parts) > 2 and parts[2].startswith(":"):
                return "wayland"
            return "remote"
        if tty.startswith("tty"):
            # On systems with a display manager, ttyN = graphical session
            # SDDM allocates different VTs (tty2, tty3, tty5, tty7…)
            import os

            dm_indicators = (
                "/run/sddm",
                "/run/gdm",
                "/run/lightdm",
            )
            for indicator in dm_indicators:
                if os.path.exists(indicator):
                    return "wayland"
            return "tty"
        return ""

    # ── Session merging ─────────────────────────────────────────

    @staticmethod
    def _merge_overlapping(
        sessions: list[SessionEntry],
    ) -> list[SessionEntry]:
        """Merge overlapping/adjacent sessions into usage periods.

        Multiple TTY/pts sessions that overlap in time (e.g. graphical
        session on tty2 + terminal on pts/0) are merged into a single
        period showing total computer usage.
        """
        if not sessions:
            return []

        now = datetime.now().astimezone()
        items = []
        for s in sessions:
            end = s.end or now
            items.append((s.start, end, s.session_type))

        # Sort by start time
        items.sort(key=lambda x: x[0])

        merged: list[SessionEntry] = []
        cur_start, cur_end, cur_type = items[0]

        for start, end, stype in items[1:]:
            # Overlap or adjacent (within 2 min gap)
            if start <= cur_end + timedelta(minutes=2):
                cur_end = max(cur_end, end)
                # Prefer graphical type
                if stype == "wayland":
                    cur_type = stype
            else:
                dur = max(0, int((cur_end - cur_start).total_seconds() / 60))
                still_active = cur_end >= now - timedelta(minutes=1)
                merged.append(
                    SessionEntry(
                        start=cur_start,
                        end=None if still_active else cur_end,
                        duration_minutes=dur,
                        tty="",
                        session_type=cur_type,
                    )
                )
                cur_start, cur_end, cur_type = start, end, stype

        dur = max(0, int((cur_end - cur_start).total_seconds() / 60))
        still_active = cur_end >= now - timedelta(minutes=1)
        merged.append(
            SessionEntry(
                start=cur_start,
                end=None if still_active else cur_end,
                duration_minutes=dur,
                tty="",
                session_type=cur_type,
            )
        )

        return merged

    # ── Aggregation helpers ───────────────────────────────────────

    @staticmethod
    def _day_parts(s: SessionEntry) -> list[tuple[str, datetime, datetime, int]]:
        """The part of a session on each local calendar day it ran: the day
        (YYYY-MM-DD), its start, its end and its minutes. Days follow the
        system's time zone with its clock changes, and minutes are counted from
        the session's start, so the parts add up to its duration."""
        begin = s.start.astimezone()
        # A finished session ends when it was recorded to, seconds included;
        # one still running, after the minutes counted so far.
        end = (s.end or begin + timedelta(minutes=s.duration_minutes)).astimezone()

        if end <= begin:
            # Started less than a minute ago: shown on its day, counting nothing.
            return [(begin.date().isoformat(), begin, begin, 0)]
        parts = []
        cursor, day = begin, begin.date()
        while cursor < end:
            midnight = datetime.combine(day + timedelta(days=1), time()).astimezone()
            stop = min(end, midnight)
            minutes = _full_minutes(begin, stop) - _full_minutes(begin, cursor)
            parts.append((day.isoformat(), cursor, stop, minutes))
            cursor, day = stop, day + timedelta(days=1)
        return parts

    @staticmethod
    def _aggregate_daily(sessions: list[SessionEntry], days: int) -> dict[str, int]:
        """Aggregate session durations by day; a session past midnight counts on
        each day for the minutes it ran that day."""
        totals: dict[str, int] = {}

        # Pre-fill with zeros for the requested date range
        today = datetime.now().date()
        for i in range(days):
            d = today - timedelta(days=i)
            totals[d.isoformat()] = 0

        for s in sessions:
            for day, _start, _stop, minutes in ActivityService._day_parts(s):
                if day in totals:
                    totals[day] += minutes

        return totals

    @staticmethod
    def _sessions_on(sessions: list[SessionEntry], date_str: str) -> list[SessionEntry]:
        """The part of each session that ran on the day `date_str`, with the
        minutes its daily total counts; a session still running keeps no end."""
        cut = []
        for s in sessions:
            parts = ActivityService._day_parts(s)
            for day, start, stop, minutes in parts:
                if day == date_str:
                    still_running = s.end is None and stop == parts[-1][2]
                    cut.append(
                        replace(
                            s,
                            start=start,
                            end=None if still_running else stop,
                            duration_minutes=minutes,
                        )
                    )
        return cut

    @staticmethod
    def _aggregate_hourly(sessions: list[SessionEntry]) -> list[int]:
        """Aggregate total minutes per hour of the local clock (0-23), with its
        clock changes: a repeated hour counts twice, a skipped one not at all.
        Minutes are counted from each session's start, so they add up to its
        duration."""
        hours = [0] * 24
        for s in sessions:
            begin = s.start.astimezone()
            end = (begin + timedelta(minutes=s.duration_minutes)).astimezone()
            cursor = begin
            while cursor < end:
                top = cursor.replace(minute=0, second=0, microsecond=0)
                stop = min(end, (top + timedelta(hours=1)).astimezone())
                hours[cursor.hour] += _full_minutes(begin, stop) - _full_minutes(begin, cursor)
                cursor = stop
        return hours
