"""Recommended settings per ECA age range, offered when the age is set.

The distribution ships /usr/share/big-parental-controls/age-defaults.json;
an administrator can override any range in
/etc/big-parental-controls/age-defaults.json (same format, untouched by
package updates). Nothing is applied without the parent's confirmation.

Format, every key optional (an absent key leaves that setting unchanged):

    {"0-12": {"daily_minutes": 90,
              "schedule": {"start": "08:00", "end": "20:00"},
              "dns": "cleanbrowsing"}}
"""

import json
import logging
import re
from pathlib import Path

from big_parental_controls.core.constants import DNS_PROVIDERS
from big_parental_controls.supervision import format_minutes
from big_parental_controls.services.accounts_service import AGE_GROUPS
from big_parental_controls.utils.i18n import setup_i18n

_ = setup_i18n()
log = logging.getLogger(__name__)

SHIPPED_FILE = Path("/usr/share/big-parental-controls/age-defaults.json")
LOCAL_FILE = Path("/etc/big-parental-controls/age-defaults.json")

# The range the Screen Time page offers, so a recommendation reads back as set.
MIN_DAILY_MINUTES = 15
MAX_DAILY_MINUTES = 720

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _parse_time(value: object) -> tuple[int, int] | None:
    match = _HHMM.match(value) if isinstance(value, str) else None
    return (int(match[1]), int(match[2])) if match else None


def _clean_entry(entry: object) -> dict:
    """Keep only the valid settings of one range."""
    if not isinstance(entry, dict):
        return {}
    clean: dict = {}
    minutes = entry.get("daily_minutes")
    if isinstance(minutes, int) and not isinstance(minutes, bool) and MIN_DAILY_MINUTES <= minutes <= MAX_DAILY_MINUTES:
        clean["daily_minutes"] = minutes
    schedule = entry.get("schedule")
    if isinstance(schedule, dict):
        start, end = _parse_time(schedule.get("start")), _parse_time(schedule.get("end"))
        if start and end and start < end:
            clean["schedule"] = {"start": schedule["start"], "end": schedule["end"]}
    dns = entry.get("dns")
    if isinstance(dns, str) and dns in DNS_PROVIDERS:
        clean["dns"] = dns
    return clean


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("Ignoring %s: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def load(shipped: Path = SHIPPED_FILE, local: Path = LOCAL_FILE) -> dict[str, dict]:
    """Settings per ECA range; a range in *local* replaces the shipped one."""
    merged = {**_read(shipped), **_read(local)}
    return {r: _clean_entry(merged.get(r)) for r in AGE_GROUPS}


def describe(entry: dict) -> list[str]:
    """One translated line per setting, for the confirmation UI."""
    lines = []
    if "daily_minutes" in entry:
        lines.append(_("Daily limit: %s") % format_minutes(entry["daily_minutes"]))
    if "schedule" in entry:
        sched = entry["schedule"]
        lines.append(_("Allowed hours: %(start)s to %(end)s") % sched)
    if "dns" in entry:
        lines.append(_("Web filter: %s") % DNS_PROVIDERS[entry["dns"]]["name"])
    return lines


def _minutes_of_day(ranges: list[dict]) -> set[int]:
    """Minutes of the day allowed by schedule ranges (time_service format)."""
    allowed: set[int] = set()
    for r in ranges:
        start = r.get("start_hour", 0) * 60 + r.get("start_min", 0)
        end = r.get("end_hour", 0) * 60 + r.get("end_min", 0)
        allowed.update(range(start, end))
    return allowed


def _some_days_only(days: list[str] | None) -> bool:
    """A schedule limited to some days of the week (names or pam_time codes)."""
    from big_parental_controls.services.time_service import DAY_CODES

    if not days:
        return False
    return {DAY_CODES.get(d.lower(), d) for d in days} != set(DAY_CODES.values())


def would_loosen(
    recommended: dict,
    daily_minutes: int,
    schedule: dict | None,
    dns_provider: str | None,
) -> bool:
    """True when applying *recommended* would relax a setting the parent made.

    *daily_minutes* (0: no limit), *schedule* (time_service.get_schedule) and
    *dns_provider* are the child's current settings. A filter the parent
    chose is kept as stricter: providers cannot be ranked.
    """
    if "daily_minutes" in recommended and 0 < daily_minutes < recommended["daily_minutes"]:
        return True
    if "schedule" in recommended and schedule:
        if _some_days_only(schedule.get("days")):  # Apply allows every day
            return True
        (sh, sm), (eh, em) = (
            _parse_time(recommended["schedule"]["start"]),
            _parse_time(recommended["schedule"]["end"]),
        )
        wanted = _minutes_of_day(
            [{"start_hour": sh, "start_min": sm, "end_hour": eh, "end_min": em}]
        )
        if not wanted <= _minutes_of_day(schedule.get("ranges", [])):
            return True
    return bool("dns" in recommended and dns_provider and dns_provider != recommended["dns"])


def apply(username: str, uid: int, entry: dict) -> list[str]:
    """Apply *entry* to the user. Blocking. Returns the settings that failed."""
    from big_parental_controls.services import time_service
    from big_parental_controls.services.dns_service import DnsService
    from big_parental_controls.services.malcontent_service import MalcontentService

    failed = []
    if "daily_minutes" in entry:
        try:
            time_service.set_daily_limit(username, entry["daily_minutes"])
        except Exception:  # noqa: BLE001 — pkexec cancelled or helper error
            failed.append("daily_minutes")
    if "schedule" in entry:
        (sh, sm), (eh, em) = (
            _parse_time(entry["schedule"]["start"]),
            _parse_time(entry["schedule"]["end"]),
        )
        ranges = [{"start_hour": sh, "start_min": sm, "end_hour": eh, "end_min": em}]
        try:
            if time_service.set_schedule(username, ranges):
                # malcontent keeps a copy of the allowed hours for the programs that read it.
                MalcontentService().set_session_limits(
                    uid, sh * 3600 + sm * 60, eh * 3600 + em * 60
                )
            else:
                failed.append("schedule")
        except Exception:  # noqa: BLE001
            failed.append("schedule")
    if "dns" in entry:
        try:
            if not DnsService().set_dns_for_user(uid, entry["dns"]):
                failed.append("dns")
        except Exception:  # noqa: BLE001
            failed.append("dns")
    return failed
