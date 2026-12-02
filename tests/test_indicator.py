"""The rules window the tray indicator opens when the rules change."""

from unittest.mock import MagicMock, patch

from big_parental_controls import indicator

STATUS = {"supervised": True, "rules_id": "r1"}


def _indicator() -> indicator.Indicator:
    """An Indicator without its bus name and tray registration."""
    item = indicator.Indicator.__new__(indicator.Indicator)
    item._loop = MagicMock()
    item._bus = MagicMock()
    item._status = None
    item._opened_for = ""
    item._tooltip = None
    item._activation_token = ""
    return item


def test_failed_window_retried() -> None:
    item = _indicator()
    with (
        patch.object(indicator, "rules_seen", return_value=""),
        patch.object(indicator, "open_window", side_effect=[False, True]) as open_window,
    ):
        item._on_status(STATUS)
        assert item._opened_for == ""
        item._on_status(STATUS)
        assert item._opened_for == "r1"
        item._on_status(STATUS)
    assert open_window.call_count == 2


def test_seen_rules_not_opened() -> None:
    item = _indicator()
    with (
        patch.object(indicator, "rules_seen", return_value="r1"),
        patch.object(indicator, "open_window") as open_window,
    ):
        item._on_status(STATUS)
    open_window.assert_not_called()
