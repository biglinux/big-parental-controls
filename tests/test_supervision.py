"""When a supervised session ends today, as the tray icon and the window say it.

Expected values are hand-computed from the status the daemon returns: the
minutes left of the daily limit and of the allowed hours."""

from datetime import datetime

import pytest

from big_parental_controls.supervision import (
    allowed_until,
    minutes_before_the_end,
    minutes_left_today,
)

AT_18_20 = datetime(2026, 12, 7, 18, 20)


@pytest.mark.parametrize(
    ("status", "left", "until", "end"),
    [
        ({}, None, None, None),
        ({"daily_limit": 120, "used_today": 80}, 40, None, 40),
        ({"daily_limit": 120, "used_today": 130}, 0, None, 0),
        ({"allowed_ends_in": 100}, None, 1200, 100),
        ({"daily_limit": 120, "used_today": 116, "allowed_ends_in": 100}, 4, 1200, 4),
        ({"daily_limit": 600, "used_today": 0, "allowed_ends_in": 10}, 600, 1110, 10),
        # Allowed hours that end after midnight show tomorrow's clock time.
        ({"allowed_ends_in": 400}, None, 60, 400),
        ({"allowed_ends_in": None}, None, None, None),
    ],
)
def test_session_end(status: dict, left: int | None, until: int | None, end: int | None) -> None:
    assert minutes_left_today(status) == left
    assert allowed_until(status, AT_18_20) == until
    assert minutes_before_the_end(status) == end
