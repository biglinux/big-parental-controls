"""Tests for age_defaults: file loading, /etc override, validation, apply."""

import json
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest

from big_parental_controls.services import age_defaults, dns_providers, time_service
from big_parental_controls.services.accounts_service import AGE_GROUPS

REPO = Path(__file__).resolve().parent.parent
SHARE = REPO / "big-parental-controls/usr/share/big-parental-controls"
SHIPPED = SHARE / "age-defaults.json"
PROVIDERS = dns_providers.load(SHARE / "dns-providers.json", Path("/nonexistent"))


def _write(path: Path, data: object) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_shipped_file_is_valid() -> None:
    raw = json.loads(SHIPPED.read_text(encoding="utf-8"))
    loaded = age_defaults.load(SHIPPED, Path("/nonexistent"), PROVIDERS)
    assert set(raw) == set(AGE_GROUPS)
    # Every shipped setting survives validation (no silent typo).
    for age_range, entry in raw.items():
        assert set(loaded[age_range]) == set(entry), age_range
        if "dns" in entry:
            assert loaded[age_range]["dns"] == dns_providers.resolve(entry["dns"], PROVIDERS)


def test_missing_files_give_empty_ranges(tmp_path: Path) -> None:
    loaded = age_defaults.load(tmp_path / "a.json", tmp_path / "b.json", PROVIDERS)
    assert loaded == {r: {} for r in AGE_GROUPS}


def test_local_range_replaces_shipped_range(tmp_path: Path) -> None:
    shipped = _write(
        tmp_path / "s.json",
        {"0-12": {"daily_minutes": 90, "dns": "cleanbrowsing"}, "13-15": {"daily_minutes": 120}},
    )
    local = _write(tmp_path / "l.json", {"0-12": {"daily_minutes": 60}})
    loaded = age_defaults.load(shipped, local, PROVIDERS)
    assert loaded["0-12"] == {"daily_minutes": 60}  # whole range replaced
    assert loaded["13-15"] == {"daily_minutes": 120}  # untouched


def test_broken_local_file_is_ignored(tmp_path: Path) -> None:
    shipped = _write(tmp_path / "s.json", {"0-12": {"daily_minutes": 90}})
    local = tmp_path / "l.json"
    local.write_text("{not json", encoding="utf-8")
    assert age_defaults.load(shipped, local, PROVIDERS)["0-12"] == {"daily_minutes": 90}


@pytest.mark.parametrize(
    "entry",
    [
        {"daily_minutes": 0},
        {"daily_minutes": 2000},
        {"daily_minutes": 10},
        {"daily_minutes": "90"},
        {"daily_minutes": True},
        {"schedule": {"start": "20:00", "end": "08:00"}},
        {"schedule": {"start": "8:00", "end": "20:00"}},
        {"schedule": {"start": "08:00"}},
        {"dns": "unknown-provider"},
        {"dns": ["cleanbrowsing"]},
        {"dns": {"cleanbrowsing": True}},
        {"dns": "cloudflare:strict"},
        {"dns": {"dns1": "not-an-ip"}},
        "not a dict",
    ],
)
def test_invalid_settings_are_dropped(tmp_path: Path, entry: object) -> None:
    shipped = _write(tmp_path / "s.json", {"0-12": entry})
    assert age_defaults.load(shipped, tmp_path / "none.json", PROVIDERS)["0-12"] == {}


def test_describe_lists_each_setting() -> None:
    entry = {
        "daily_minutes": 90,
        "schedule": {"start": "08:00", "end": "20:00"},
        "dns": dns_providers.resolve("cloudflare:adult", PROVIDERS),
    }
    lines = age_defaults.describe(entry, PROVIDERS)
    assert len(lines) == 3
    assert age_defaults.format_minutes(90) in lines[0]
    assert "08:00" in lines[1] and "20:00" in lines[1]
    assert "Cloudflare" in lines[2]
    assert age_defaults.describe({}, PROVIDERS) == []


@pytest.fixture
def services():
    """Fake time_service and dns_service (they need pkexec and GIR)."""
    time_service = MagicMock()
    time_service.set_schedule.return_value = True
    dns = MagicMock()
    dns.DnsService.return_value.set_dns_for_user.return_value = True
    pkg = sys.modules["big_parental_controls.services"]
    time_mod = ModuleType("big_parental_controls.services.time_service")
    time_mod.set_daily_limit = time_service.set_daily_limit
    time_mod.set_schedule = time_service.set_schedule
    dns_mod = ModuleType("big_parental_controls.services.dns_service")
    dns_mod.DnsService = dns.DnsService
    malcontent = MagicMock()
    malcontent.set_session_schedule.return_value = True
    malcontent_mod = ModuleType("big_parental_controls.services.malcontent_service")
    malcontent_mod.set_session_schedule = malcontent.set_session_schedule
    fakes = {module.__name__: module for module in (time_mod, dns_mod, malcontent_mod)}
    with (
        patch.dict(sys.modules, fakes),
        patch.object(pkg, "time_service", time_mod, create=True),
    ):
        yield time_service, dns.DnsService.return_value, malcontent


def test_apply_all_settings(services) -> None:
    time_service, dns, malcontent = services
    entry = {
        "daily_minutes": 90,
        "schedule": {"start": "08:30", "end": "20:00"},
        "dns": dns_providers.resolve("cleanbrowsing:adult", PROVIDERS),
    }
    assert age_defaults.apply("lana", 1001, entry) == []
    time_service.set_daily_limit.assert_called_once_with("lana", 90)
    time_service.set_schedule.assert_called_once_with(
        "lana", [{"start_hour": 8, "start_min": 30, "end_hour": 20, "end_min": 0}]
    )
    dns.set_dns_for_user.assert_called_once_with(1001, "cleanbrowsing", level="adult")
    # 08:30 and 20:00 as seconds since midnight.
    malcontent.set_session_schedule.assert_called_once_with(1001, 30600, 72000)


def test_apply_custom_dns(services) -> None:
    _time_service, dns, _malcontent = services
    entry = {"dns": dns_providers.resolve({"dns1": "86.54.11.12", "dns2": "86.54.11.212"}, {})}
    assert age_defaults.apply("lana", 1001, entry) == []
    dns.set_dns_for_user.assert_called_once_with(
        1001, "custom", custom_dns1="86.54.11.12", custom_dns2="86.54.11.212"
    )


def test_apply_only_given_settings(services) -> None:
    time_service, dns, _malcontent = services
    assert age_defaults.apply("lana", 1001, {"daily_minutes": 60}) == []
    time_service.set_schedule.assert_not_called()
    dns.set_dns_for_user.assert_not_called()


def test_apply_reports_failures(services) -> None:
    time_service, dns, _malcontent = services
    time_service.set_daily_limit.side_effect = RuntimeError("pkexec cancelled")
    dns.set_dns_for_user.return_value = False
    entry = {
        "daily_minutes": 90,
        "schedule": {"start": "08:00", "end": "20:00"},
        "dns": dns_providers.resolve("cloudflare", PROVIDERS),
    }
    assert age_defaults.apply("lana", 1001, entry) == ["daily_minutes", "dns"]


def test_apply_skips_window_when_hours_fail(services) -> None:
    time_service, _dns, malcontent = services
    time_service.set_schedule.return_value = False
    entry = {"schedule": {"start": "08:00", "end": "20:00"}}
    assert age_defaults.apply("lana", 1001, entry) == ["schedule"]
    malcontent.set_session_schedule.assert_not_called()


def test_apply_reports_malcontent_window_failure(services) -> None:
    _time_service, _dns, malcontent = services
    malcontent.set_session_schedule.return_value = False
    entry = {"schedule": {"start": "08:00", "end": "20:00"}}
    assert age_defaults.apply("lana", 1001, entry) == ["schedule"]


REC = {
    "daily_minutes": 90,
    "schedule": {"start": "08:00", "end": "20:00"},
    # as load() returns it: resolved
    "dns": {"provider": "cleanbrowsing", "level": "strict", "dns1": "185.228.168.168"},
}


def _ranges(*spans: tuple[int, int]) -> dict:
    return {
        "ranges": [{"start_hour": s, "start_min": 0, "end_hour": e, "end_min": 0} for s, e in spans]
    }


@pytest.mark.parametrize(
    ("daily", "schedule", "dns", "loosen"),
    [
        (0, None, None, False),  # nothing set yet: Apply is the default
        (120, None, None, False),  # 90 min is stricter than 120
        (30, None, None, True),  # 30 min would become 90
        (90, _ranges((8, 20)), ("cleanbrowsing", "strict"), False),  # already the same
        (0, _ranges((7, 21)), None, False),  # wider window: 08-20 is stricter
        (0, _ranges((9, 18)), None, True),  # 09-18 would widen to 08-20
        (0, _ranges((8, 12), (14, 20)), None, True),  # the 12-14 gap would open
        (0, {**_ranges((7, 21)), "days": ["saturday", "sunday"]}, None, True),
        (0, {**_ranges((7, 21)), "days": list(time_service.DAY_CODES)}, None, False),
        (0, None, ("cleanbrowsing", "adult"), True),  # another level the parent chose
        (0, None, ("cloudflare", "adult"), True),  # a filter the parent chose
        (0, None, ("custom", "9.9.9.9"), True),  # custom servers
    ],
)
def test_would_loosen(
    daily: int, schedule: dict | None, dns: tuple[str, str] | None, loosen: bool
) -> None:
    """Enter ("Apply") must not relax what the parent already set."""
    assert age_defaults.would_loosen(REC, daily, schedule, dns) is loosen


def test_would_loosen_ignores_settings_not_recommended() -> None:
    assert age_defaults.would_loosen({}, 30, _ranges((9, 10)), ("cloudflare", "adult")) is False


def test_filter_key() -> None:
    """A stored config is compared on what it really applies (identify)."""
    resolved = {"provider": "dns4eu", "level": "strict", "dns1": "86.54.11.12"}
    assert age_defaults.filter_key(resolved) == ("dns4eu", "strict")
    typed = {"provider": "custom", "dns1": "86.54.11.12"}
    assert age_defaults.filter_key(typed, PROVIDERS) == ("dns4eu", "strict")
    assert age_defaults.filter_key(typed) == ("custom", "86.54.11.12")
    stale = {"provider": "dns4eu", "level": "strict", "dns1": "9.9.9.9"}
    assert age_defaults.filter_key(stale, PROVIDERS) == ("custom", "9.9.9.9")
    assert age_defaults.filter_key({"provider": "custom", "dns1": "9.9.9.9"}) == (
        "custom",
        "9.9.9.9",
    )


def test_shipped_minors_get_the_strict_family_filter() -> None:
    """CleanBrowsing's "adult" level answers mozilla.cloudflare-dns.com, so
    DNS over HTTPS by name gets past it; "strict" does not."""
    loaded = age_defaults.load(SHIPPED, Path("/nonexistent"), PROVIDERS)
    for age_range in ("0-12", "13-15"):
        assert loaded[age_range]["dns"]["level"] == "strict", age_range


def test_merge_recommendation_keeps_what_the_child_lacks() -> None:
    """A child with only a daily limit must not erase the recommended
    hours and filter for every future child of that age."""
    shipped = {
        "daily_minutes": 90,
        "schedule": {"start": "08:00", "end": "20:00"},
        "dns": "cleanbrowsing:strict",
    }
    merged, kept = age_defaults.merge_recommendation({"daily_minutes": 60}, shipped)
    assert merged == {**shipped, "daily_minutes": 60}
    assert kept == ["schedule", "dns"]
    merged, kept = age_defaults.merge_recommendation(shipped, {})
    assert merged == shipped
    assert kept == []
