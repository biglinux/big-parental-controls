"""Tests for the activity_service module."""

import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from gi.repository import Gio

from big_parental_controls.services.activity_service import (
    ActivityService,
    SessionEntry,
)


@pytest.fixture(autouse=True)
def local_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    """Sets the process time zone, as the system's would be: Sao Paulo (no
    clock changes) unless a test asks for another."""

    def set_zone(name: str) -> None:
        monkeypatch.setenv("TZ", name)
        time.tzset()

    set_zone("America/Sao_Paulo")
    yield set_zone
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def service() -> ActivityService:
    return ActivityService()


class TestParseLastLine:
    """Tests for _parse_last_line parsing."""

    def test_normal_session(self, service: ActivityService) -> None:
        line = (
            "rafael   tty5                          "
            "2026-03-17T03:58:54-03:00 - 2026-03-17T04:09:59-03:00  (00:11)"
        )
        entry = service._parse_last_line(line, "rafael")
        assert entry is not None
        assert entry.duration_minutes == 11
        assert entry.tty == "tty5"
        # On systems with a display manager (sddm/gdm), ttyN → "wayland"
        assert entry.session_type in ("tty", "wayland")

    def test_still_logged_in(self, service: ActivityService) -> None:
        line = "bruno    tty2                          2026-03-17T17:55:53-03:00   still logged in"
        entry = service._parse_last_line(line, "bruno")
        assert entry is not None
        assert entry.end is None
        assert entry.duration_minutes > 0

    def test_crash_session(self, service: ActivityService) -> None:
        line = (
            "bruno    tty3                          "
            "2026-03-17T06:32:28-03:00 - crash                    (11:18)"
        )
        entry = service._parse_last_line(line, "bruno")
        assert entry is not None
        assert entry.duration_minutes == 678  # 11h18m

    @pytest.mark.parametrize("ending", ["down", "crash"])
    def test_session_ended_with_system(self, service: ActivityService, ending: str) -> None:
        # As `last` prints a session that ended at a shutdown or a crash: no
        # end time, only its length.
        line = f"kid      tty7      2026-12-01T21:00:33-03:00 - {ending}      (12:30)"
        entry = service._parse_last_line(line, "kid")
        assert entry is not None
        assert entry.end == datetime.fromisoformat("2026-12-02T09:30:33-03:00")
        (merged,) = service._merge_overlapping([entry])
        assert merged.end is not None
        parts = [(day, minutes) for day, _start, _end, minutes in service._day_parts(merged)]
        assert parts == [("2026-12-01", 179), ("2026-12-02", 571)]

    def test_session_without_logout(self, service: ActivityService) -> None:
        line = "kid      tty7      2026-12-01T21:00:33-03:00 - gone - no logout"
        assert service._parse_last_line(line, "kid") is None

    def test_pts_with_display(self, service: ActivityService) -> None:
        line = (
            "bruno    pts/0        :0               "
            "2026-03-17T04:28:32-03:00 - 2026-03-17T06:32:17-03:00  (02:03)"
        )
        entry = service._parse_last_line(line, "bruno")
        assert entry is not None
        assert entry.session_type == "wayland"
        assert entry.duration_minutes == 123

    def test_wrong_username_returns_none(self, service: ActivityService) -> None:
        line = (
            "rafael   tty5                          "
            "2026-03-17T03:58:54-03:00 - 2026-03-17T04:09:59-03:00  (00:11)"
        )
        assert service._parse_last_line(line, "bruno") is None

    def test_reboot_line_ignored(self, service: ActivityService) -> None:
        line = "reboot   system boot  6.18.12-1-MANJA* 2026-03-17T04:26:35-03:00   still running"
        assert service._parse_last_line(line, "reboot") is None

    def test_empty_line(self, service: ActivityService) -> None:
        assert service._parse_last_line("", "bruno") is None

    def test_remote_session(self, service: ActivityService) -> None:
        line = (
            "bruno    pts/1        192.168.1.41     "
            "2026-03-17T18:08:34-03:00 - 2026-03-17T18:08:34-03:00  (00:00)"
        )
        entry = service._parse_last_line(line, "bruno")
        assert entry is not None
        assert entry.session_type == "remote"


class TestAggregatDaily:
    """Tests for daily aggregation."""

    def test_empty_sessions(self, service: ActivityService) -> None:
        result = service._aggregate_daily([], 7)
        assert len(result) == 7
        assert all(v == 0 for v in result.values())

    def test_aggregates_by_day(self, service: ActivityService) -> None:
        # Noon keeps all four hours of sessions on today at any time of day.
        now = datetime.now(tz=timezone(timedelta(hours=-3))).replace(hour=12, minute=0)
        sessions = [
            SessionEntry(
                start=now - timedelta(hours=2),
                end=now - timedelta(hours=1),
                duration_minutes=60,
                tty="tty2",
                session_type="tty",
            ),
            SessionEntry(
                start=now - timedelta(hours=4),
                end=now - timedelta(hours=3),
                duration_minutes=60,
                tty="tty2",
                session_type="tty",
            ),
        ]
        result = service._aggregate_daily(sessions, 7)
        today_key = now.date().isoformat()
        assert result[today_key] == 120

    def test_session_past_midnight_split(self, service: ActivityService) -> None:
        # 23:00 to 01:30: 60 minutes before midnight and 90 after it, on the
        # local clock the totals use.
        today = datetime.now().astimezone().replace(hour=1, minute=30, second=0, microsecond=0)
        start = today - timedelta(hours=2, minutes=30)
        session = SessionEntry(start=start, end=today, duration_minutes=150, tty="tty2")
        result = service._aggregate_daily([session], 7)
        assert result[start.date().isoformat()] == 60
        assert result[today.date().isoformat()] == 90

    def test_day_details_match_split(self, service: ActivityService) -> None:
        # The same 23:00 to 01:30 session: each day's sessions and hours hold
        # the minutes its total counts.
        today = datetime.now().astimezone().replace(hour=1, minute=30, second=0, microsecond=0)
        start = today - timedelta(hours=2, minutes=30)
        session = SessionEntry(start=start, end=today, duration_minutes=150, tty="tty2")
        before = service._sessions_on([session], start.date().isoformat())
        after = service._sessions_on([session], today.date().isoformat())
        midnight = today.replace(hour=0, minute=0)
        assert [(s.start, s.end, s.duration_minutes) for s in before] == [(start, midnight, 60)]
        assert [(s.start, s.end, s.duration_minutes) for s in after] == [(midnight, today, 90)]
        assert sum(service._aggregate_hourly(after)) == 90
        assert service._sessions_on([session], (today + timedelta(days=1)).date().isoformat()) == []

    @pytest.mark.parametrize(
        ("start", "minutes", "first_day", "second_day"),
        [
            # 23:59:30 for 2 minutes: the first full minute ends after midnight.
            ("2026-03-17T23:59:30", 2, 0, 2),
            # 23:30:30 for 120 minutes: 29 full minutes before midnight.
            ("2026-03-17T23:30:30", 120, 29, 91),
        ],
    )
    def test_day_details_match_totals(
        self,
        service: ActivityService,
        local_zone: Callable[[str], None],
        start: str,
        minutes: int,
        first_day: int,
        second_day: int,
    ) -> None:
        local_zone("America/Sao_Paulo")
        session = SessionEntry(
            start=datetime.fromisoformat(start).astimezone(),
            end=None,
            duration_minutes=minutes,
            tty="tty2",
        )
        totals = service._aggregate_daily([session], 4000)
        assert (totals["2026-03-17"], totals["2026-03-18"]) == (first_day, second_day)
        for day in ("2026-03-17", "2026-03-18"):
            on_day = service._sessions_on([session], day)
            assert sum(s.duration_minutes for s in on_day) == totals[day]

    def test_day_with_clock_change(
        self, service: ActivityService, local_zone: Callable[[str], None]
    ) -> None:
        # US Eastern falls back on 2026-11-01, a 25-hour day: a session from
        # its midnight to the next one counts all 1500 minutes on that day.
        local_zone("America/New_York")
        begin = datetime.fromisoformat("2026-11-01T00:00:00-04:00")
        session = SessionEntry(start=begin, end=None, duration_minutes=1500, tty="tty2")
        totals = service._aggregate_daily([session], 4000)
        assert (totals["2026-11-01"], totals["2026-11-02"]) == (1500, 0)

    @pytest.mark.parametrize(
        ("start", "minutes", "end", "hours"),
        [
            # Falling back: 00:30 EDT for 120 minutes ends at 01:30 EST, and
            # hour 1 runs twice.
            ("2026-11-01T00:30:00-04:00", 120, "2026-11-01T01:30:00-05:00", {0: 30, 1: 90}),
            # Springing forward: 01:30 EST for 60 minutes ends at 03:30 EDT,
            # and hour 2 never runs.
            ("2026-03-08T01:30:00-05:00", 60, "2026-03-08T03:30:00-04:00", {1: 30, 3: 30}),
        ],
    )
    def test_day_details_on_clock_change(
        self,
        service: ActivityService,
        local_zone: Callable[[str], None],
        start: str,
        minutes: int,
        end: str,
        hours: dict[int, int],
    ) -> None:
        local_zone("America/New_York")
        begin, finish = datetime.fromisoformat(start), datetime.fromisoformat(end)
        session = SessionEntry(start=begin, end=finish, duration_minutes=minutes, tty="tty2")
        (part,) = service._sessions_on([session], begin.date().isoformat())
        assert (part.end.strftime("%H:%M"), part.end.utcoffset()) == (
            finish.strftime("%H:%M"),
            finish.utcoffset(),
        )
        hourly = service._aggregate_hourly([part])
        assert {hour: m for hour, m in enumerate(hourly) if m} == hours

    def test_recorded_end_kept(self, service: ActivityService) -> None:
        begin = datetime.fromisoformat("2026-03-17T10:00:50-03:00")
        end = datetime.fromisoformat("2026-03-17T10:02:10-03:00")
        session = SessionEntry(start=begin, end=end, duration_minutes=1, tty="tty2")
        (part,) = service._sessions_on([session], "2026-03-17")
        assert (part.end, part.duration_minutes) == (end, 1)

    def test_session_just_started(self, service: ActivityService) -> None:
        begin = datetime.fromisoformat("2026-03-17T10:00:20-03:00")
        session = SessionEntry(start=begin, end=None, duration_minutes=0, tty="tty2")
        (part,) = service._sessions_on([session], "2026-03-17")
        assert (part.start, part.end, part.duration_minutes) == (begin, None, 0)


class TestAggregateHourly:
    """Tests for hourly distribution."""

    def test_empty_sessions(self, service: ActivityService) -> None:
        result = service._aggregate_hourly([])
        assert len(result) == 24
        assert sum(result) == 0

    def test_single_hour_session(self, service: ActivityService) -> None:
        tz = timezone(timedelta(hours=-3))
        start = datetime(2026, 3, 17, 10, 0, tzinfo=tz)
        end = datetime(2026, 3, 17, 10, 30, tzinfo=tz)
        sessions = [
            SessionEntry(
                start=start,
                end=end,
                duration_minutes=30,
                tty="tty2",
                session_type="tty",
            )
        ]
        result = service._aggregate_hourly(sessions)
        assert result[10] == 30
        assert sum(result) == 30

    def test_multi_hour_session(self, service: ActivityService) -> None:
        tz = timezone(timedelta(hours=-3))
        start = datetime(2026, 3, 17, 9, 30, tzinfo=tz)
        end = datetime(2026, 3, 17, 11, 30, tzinfo=tz)
        sessions = [
            SessionEntry(
                start=start,
                end=end,
                duration_minutes=120,
                tty="tty2",
                session_type="tty",
            )
        ]
        result = service._aggregate_hourly(sessions)
        assert result[9] == 30  # 30 min remaining in hour 9
        assert result[10] == 60  # full hour 10
        assert result[11] == 30  # 30 min in hour 11
        assert sum(result) == 120


class TestExtractDuration:
    """Tests for duration regex extraction."""

    def test_simple_duration(self) -> None:
        line = "rafael   tty5  2026-03-17T03:58:54-03:00 - 2026-03-17T04:09:59-03:00  (00:11)"
        assert ActivityService._extract_duration_from_line(line) == 11

    def test_multi_hour_duration(self) -> None:
        line = "bruno    tty3  2026-03-17T06:32:28-03:00 - crash  (11:18)"
        assert ActivityService._extract_duration_from_line(line) == 678

    def test_days_plus_hours(self) -> None:
        line = "user     tty2  2026-03-01T00:00-03:00 - 2026-03-03T12:00-03:00  (2+12:00)"
        assert ActivityService._extract_duration_from_line(line) == 2 * 1440 + 720

    def test_no_duration(self) -> None:
        line = "bruno    tty2  2026-03-17T17:55:53-03:00   still logged in"
        assert ActivityService._extract_duration_from_line(line) == 0


class TestAppUsage:
    """Per-program minutes come from the daemon, which owns the activity folder."""

    def test_day_app_usage_from_daemon(self, monkeypatch: object) -> None:
        import big_parental_controls.services.activity_service as mod

        rows = [
            {"app": "dbus-broker-lau", "display_name": "Dbus broker lau", "minutes": 9},
            {"app": "firefox", "display_name": "Firefox", "minutes": 3},
            {"app": "code", "display_name": "Code", "minutes": 2},
        ]
        monkeypatch.setattr(mod.DaemonClient, "get_day_app_usage", lambda _self, user, day: rows)
        monkeypatch.setattr(
            mod,
            "_menu_names",
            lambda: {"firefox": "Firefox Web Browser", "code": "Visual Studio Code"},
        )
        entries = ActivityService().get_day_app_usage("testuser", "2026-03-17")
        # A process without a menu entry is left out; the others take their menu name.
        assert [(e.display_name, e.minutes) for e in entries] == [
            ("Firefox Web Browser", 3),
            ("Visual Studio Code", 2),
        ]


def _desktop_entry(name: str, command: str) -> Gio.AppInfo:
    import gi

    gi.require_version("GioUnix", "2.0")
    from gi.repository import GioUnix, GLib

    keyfile = GLib.KeyFile()
    data = f"[Desktop Entry]\nType=Application\nName={name}\nExec={command}\n"
    keyfile.load_from_data(data, len(data.encode()), GLib.KeyFileFlags.NONE)
    return GioUnix.DesktopAppInfo.new_from_keyfile(keyfile)


def test_menu_names_by_process(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from big_parental_controls.services import activity_service

    # GIO refuses an entry whose program is missing, so each one gets its own.
    for name in ("kate", "libreoffice"):
        program = tmp_path / name
        program.write_text("#!/bin/sh\n")
        program.chmod(0o755)
    entries = [
        _desktop_entry("Audacity", "env UBUNTU_MENUPROXY=0 audacity %F"),
        _desktop_entry("Session", "env -u DISPLAY audacity %F"),
        _desktop_entry("Kate", f"{tmp_path}/kate -b %U"),
        _desktop_entry("Script", "sh -c 'echo hi'"),
        _desktop_entry("Writer", f"{tmp_path}/libreoffice --writer %U"),
        _desktop_entry("Calc", f"{tmp_path}/libreoffice --calc %U"),
    ]
    monkeypatch.setattr(Gio.AppInfo, "get_all", staticmethod(lambda: entries))
    # A launcher, an env option and an executable two entries share name no program.
    assert activity_service._menu_names() == {"audacity": "Audacity", "kate": "Kate"}
