"""Tests for "use as recommended settings": current settings -> /etc file."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest

from big_parental_controls.services import age_defaults, dns_providers

REPO = Path(__file__).resolve().parent.parent
SHARE = REPO / "big-parental-controls/usr/share/big-parental-controls"
HELPER = REPO / "big-parental-controls/usr/lib/big-parental-controls/group-helper"
SRC = REPO / "src"
PROVIDERS = dns_providers.load(SHARE / "dns-providers.json", Path("/nonexistent"))

# A child's settings as the app stores them: one range, every day.
CHILD_LIMITS = {
    "schedule": {
        "ranges": [{"start_hour": 9, "start_min": 0, "end_hour": 21, "end_min": 0}],
        "days": None,
    },
    "daily_minutes": 120,
}
CHILD_DNS = {"provider": "custom", "dns1": "86.54.11.12", "dns2": "86.54.11.212"}


@pytest.fixture
def current():
    """Fake time_service / DnsService returning the given user settings."""
    state = {"minutes": 0, "schedule": None, "dns": None}
    time_mod = ModuleType("big_parental_controls.services.time_service")
    time_mod.get_daily_limit = lambda _u: state["minutes"]
    time_mod.get_schedule = lambda _u: state["schedule"]
    dns_mod = ModuleType("big_parental_controls.services.dns_service")
    dns_mod.DnsService = MagicMock()
    dns_mod.DnsService.return_value.get_dns_for_user.side_effect = lambda _uid: state["dns"]
    pkg = sys.modules["big_parental_controls.services"]
    with (
        patch.dict(sys.modules, {time_mod.__name__: time_mod, dns_mod.__name__: dns_mod}),
        patch.object(pkg, "time_service", time_mod, create=True),
        patch.object(dns_providers, "load", return_value=PROVIDERS),
    ):
        yield state


def test_from_current_lana(current) -> None:
    current.update(minutes=120, schedule=CHILD_LIMITS["schedule"], dns=CHILD_DNS)
    entry, skipped = age_defaults.from_current("lana", 1001)
    assert entry == {
        "daily_minutes": 120,
        "schedule": {"start": "09:00", "end": "21:00"},
        "dns": "dns4eu:strict",  # DNS4EU typed as custom is recognised
    }
    assert skipped == []


def test_from_current_nothing(current) -> None:
    assert age_defaults.from_current("kid", 1002) == ({}, [])


def test_from_current_schedule_not_representable(current) -> None:
    two_ranges = {
        "ranges": [
            {"start_hour": 8, "end_hour": 12},
            {"start_hour": 14, "end_hour": 20},
        ],
        "days": None,
    }
    current.update(schedule=two_ranges)
    assert age_defaults.from_current("kid", 1002) == ({}, ["schedule"])
    current.update(schedule={"ranges": [{"start_hour": 8, "end_hour": 20}], "days": ["monday"]})
    assert age_defaults.from_current("kid", 1002) == ({}, ["schedule"])


def test_from_current_unknown_custom_dns(current) -> None:
    current.update(dns={"provider": "custom", "dns1": "10.0.0.53", "dns2": "10.0.0.54"})
    entry, _skipped = age_defaults.from_current("kid", 1002)
    assert entry == {"dns": {"dns1": "10.0.0.53", "dns2": "10.0.0.54"}}


def test_from_current_keeps_only_what_can_be_saved(current) -> None:
    """The dialog shows what is saved: an IPv6 custom server cannot be a
    recommendation (the redirect is IPv4), it is left out and reported."""
    current.update(minutes=60, dns={"provider": "custom", "dns1": "2001:db8::53"})
    assert age_defaults.from_current("kid", 1002) == ({"daily_minutes": 60}, ["dns"])


def test_from_current_empty_secondary_dns(current) -> None:
    current.update(dns={"provider": "custom", "dns1": "10.0.0.53", "dns2": ""})
    entry, skipped = age_defaults.from_current("kid", 1002)
    assert entry == {"dns": {"dns1": "10.0.0.53", "dns2": "10.0.0.53"}}
    assert skipped == []


def _helper_save_script() -> str:
    """The python code group-helper runs for age-defaults-save."""
    text = HELPER.read_text(encoding="utf-8")
    block = text[text.index("    age-defaults-save)") :]
    return re.search(r"<< 'PYEOF'\n(.*?)\nPYEOF", block, re.S).group(1)


def _helper_save(
    path: Path, age_range: str, entry: object, local_providers: Path | None = None
) -> int:
    """Run the helper's code as write_state does: the new file on stdout."""
    raw = entry if isinstance(entry, str) else json.dumps(entry)
    result = subprocess.run(
        [
            sys.executable,
            # The helper's -I without -E, which would drop PYTHONPATH.
            "-s",
            "-P",
            "-B",
            "-c",
            _helper_save_script(),
            str(path),
            age_range,
            raw,
            str(SHARE / "dns-providers.json"),
            str(local_providers or path.parent / "no-local-providers.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(SRC)},
    )
    if result.returncode == 0:
        path.write_text(result.stdout)
    return result.returncode


def test_saved_recommendation_is_offered_back(current, tmp_path: Path) -> None:
    """from_current -> group-helper -> load(): the child's settings come back."""
    current.update(minutes=120, schedule=CHILD_LIMITS["schedule"], dns=CHILD_DNS)
    entry, _skipped = age_defaults.from_current("lana", 1001)
    local = tmp_path / "age-defaults.json"
    assert _helper_save(local, "0-12", entry) == 0
    loaded = age_defaults.load(SHARE / "age-defaults.json", local, PROVIDERS)
    assert loaded["0-12"] == {
        "daily_minutes": 120,
        "schedule": {"start": "09:00", "end": "21:00"},
        "dns": dns_providers.resolve("dns4eu:strict", PROVIDERS),
    }
    assert loaded["13-15"]["daily_minutes"] == 120  # shipped value, untouched


def test_helper_merges_ranges(tmp_path: Path) -> None:
    local = tmp_path / "age-defaults.json"
    assert _helper_save(local, "0-12", {"daily_minutes": 60}) == 0
    assert _helper_save(local, "13-15", {"dns": "cleanbrowsing:adult"}) == 0
    assert _helper_save(local, "0-12", {"daily_minutes": 90}) == 0
    assert json.loads(local.read_text()) == {
        "0-12": {"daily_minutes": 90},
        "13-15": {"dns": "cleanbrowsing:adult"},
    }


@pytest.mark.parametrize(
    "entry",
    [
        {"daily_minutes": 0},
        {"daily_minutes": "90"},
        {"schedule": {"start": "21:00", "end": "09:00"}},
        {"schedule": {"start": "9:00", "end": "21:00"}},
        {"dns": "evil; rm -rf /"},
        {"dns": {"dns1": "not-an-ip"}},
        {"dns": "cleanbrowsing:bogus"},
        {"dns": "cleanbrowsing\n"},
        {"schedule": {"start": "09:00\n", "end": "21:00"}},
        {"unknown": 1},
        {"daily_minutes": 10},
        {"dns": {"dns1": 16843011}},
        {"dns": "cloudflare:strict"},
        {"dns": "nosuchprovider"},
        {"schedule": {"start": "08:09", "end": "08:\uff11\uff10"}},
        {},
        "not json",
        [],
    ],
)
def test_helper_rejects_invalid(tmp_path: Path, entry: object) -> None:
    local = tmp_path / "age-defaults.json"
    assert _helper_save(local, "0-12", entry) != 0
    assert not local.exists()


def test_save_local_calls_helper() -> None:
    done = subprocess.CompletedProcess([], 0)
    with patch("subprocess.run", return_value=done) as run:
        assert age_defaults.save_local("0-12", {"daily_minutes": 60}) is True
    args = run.call_args.args[0]
    assert args[2:4] == ["age-defaults-save", "0-12"]
    assert json.loads(args[4]) == {"daily_minutes": 60}
    assert age_defaults.save_local("12", {}) is False


def test_helper_ignores_an_invalid_local_provider(tmp_path: Path) -> None:
    """The helper reads providers as the app does: a broken local entry keeps the shipped one."""
    local_providers = tmp_path / "dns-providers.json"
    local_providers.write_text('{"cleanbrowsing": null}')
    local = tmp_path / "age-defaults.json"
    assert _helper_save(local, "0-12", {"dns": "cleanbrowsing:strict"}, local_providers) == 0
    assert json.loads(local.read_text())["0-12"] == {"dns": "cleanbrowsing:strict"}


@pytest.mark.parametrize("existing", ["{\"0-12\": {\"daily_minutes\": 60},}", "[]"])
def test_helper_keeps_a_file_it_cannot_read(tmp_path: Path, existing: str) -> None:
    """Guards: persisted data: an override that does not parse keeps its ranges."""
    local = tmp_path / "age-defaults.json"
    local.write_text(existing)
    assert _helper_save(local, "16-17", {"daily_minutes": 90}) != 0
    assert local.read_text() == existing
