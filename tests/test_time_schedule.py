"""The pam_time rule time_service writes for a schedule.

Expected rules follow pam_time's syntax (time.conf(5)): day codes run
together in one term, terms joined by "|".
"""

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from big_parental_controls.services import time_service

RANGE = {"start_hour": 8, "start_min": 0, "end_hour": 20, "end_min": 30}


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (None, "Al0800-2030"),
        (["monday", "tuesday"], "MoTu0800-2030"),
        (["saturday", "sunday"], "SaSu0800-2030"),
    ],
)
def test_schedule_timespec(days: list[str] | None, expected: str) -> None:
    with (
        patch.object(time_service.subprocess, "run") as run,
        patch.object(time_service, "_load_limits", return_value={}),
        patch.object(time_service, "_save_limits"),
        patch.object(time_service, "_enable_timer"),
    ):
        assert time_service.set_schedule("kid", [RANGE], days)
    argv = run.call_args_list[0].args[0]
    assert argv[-3:] == ["time-schedule-set", "kid", expected]


def test_schedule_ranges_joined() -> None:
    late = {"start_hour": 21, "end_hour": 22}
    with (
        patch.object(time_service.subprocess, "run") as run,
        patch.object(time_service, "_load_limits", return_value={}),
        patch.object(time_service, "_save_limits"),
        patch.object(time_service, "_enable_timer"),
    ):
        time_service.set_schedule("kid", [RANGE, late], ["friday"])
    assert run.call_args_list[0].args[0][-1] == "Fr0800-2030|Fr2100-2200"
