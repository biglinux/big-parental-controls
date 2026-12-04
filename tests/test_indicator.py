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
    item._warned_at = None
    item._notification_id = 0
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


def test_end_warned_once_per_mark() -> None:
    """Guards: regression: the child gets one notification as the session's end
    comes within 5 minutes and one within 1, and again after time was given back."""
    item = _indicator()
    warned = []
    for ending in (30, 6, 5, 4, 2, 1, 0, 20, 3, 1, 4, 1):
        item._bus.call.reset_mock()
        item._warn_of_ending(ending)
        if item._bus.call.called:
            warned.append(ending)
    assert warned == [5, 1, 3, 1, 4, 1]


def test_end_warning_text() -> None:
    item = _indicator()
    item._notification_id = 7
    item._warn_of_ending(4)
    method, params = item._bus.call.call_args.args[3:5]
    app, replaces, _icon, summary, body = params.unpack()[:5]
    assert method == "Notify"
    assert replaces == 7
    assert "4" in summary
    assert app and body


def test_failed_warning_retried() -> None:
    item = _indicator()
    item._warn_of_ending(1)
    bus = MagicMock()
    bus.call_finish.side_effect = indicator.GLib.Error("no notification service")
    item._on_notified(bus, MagicMock())
    item._bus.call.reset_mock()
    item._warn_of_ending(1)
    assert item._bus.call.called
