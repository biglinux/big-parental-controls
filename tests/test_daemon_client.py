"""Tests for the DaemonClient D-Bus wrapper.

Replies are the unpacked tuples GDBus returns for the daemon's signatures:
`as` for the monitored users, `b` for the toggles, `s` holding JSON for the
activity reads."""

from unittest.mock import patch

import pytest

from big_parental_controls.daemon_client.client import DaemonClient

CALL = "big_parental_controls.daemon_client.client._call"


@pytest.fixture
def client() -> DaemonClient:
    return DaemonClient()


class TestGetMonitoredUsers:
    @patch(CALL)
    def test_multiple_users(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = (["minibruno", "tata"],)
        assert client.get_monitored_users() == ["minibruno", "tata"]

    @patch(CALL)
    def test_empty_list(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ([],)
        assert client.get_monitored_users() == []

    @patch(CALL)
    def test_daemon_unavailable(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = None
        assert client.get_monitored_users() == []


class TestEnableDisable:
    @patch(CALL)
    def test_enable_success(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = (True,)
        assert client.enable_user("minibruno", 1002) is True
        assert mock_call.call_args.args[2].unpack() == ("minibruno", 1002)

    @patch(CALL)
    def test_enable_failure(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = None
        assert client.enable_user("minibruno", 1002) is False

    @patch(CALL)
    def test_disable_success(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = (True,)
        assert client.disable_user("minibruno") is True

    @patch(CALL)
    def test_disable_refused(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = (False,)
        assert client.disable_user("minibruno") is False


class TestJsonReads:
    @patch(CALL)
    def test_daily_totals(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ('{"2026-03-17": 120, "2026-03-18": 45}',)
        assert client.get_daily_totals("minibruno", 2) == {"2026-03-17": 120, "2026-03-18": 45}
        assert mock_call.call_args.args[2].unpack() == ("minibruno", 2)

    @patch(CALL)
    def test_app_usage_keeps_accents(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ('[{"app": "gimp", "display_name": "Edição", "minutes": 90}]',)
        assert client.get_app_usage("minibruno") == [
            {"app": "gimp", "display_name": "Edição", "minutes": 90}
        ]

    @patch(CALL)
    def test_malformed_json_gives_default(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ("{not json}",)
        assert client.get_app_usage("minibruno") == []

    @patch(CALL)
    def test_daemon_down_gives_default(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = None
        assert client.get_daily_totals("minibruno") == {}

    @patch(CALL)
    def test_hourly_needs_24_slots(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ("[1, 2, 3]",)
        assert client.get_hourly_distribution("minibruno") == [0] * 24
        slots = [0] * 24
        slots[10] = 30
        mock_call.return_value = (str(slots),)
        assert client.get_hourly_distribution("minibruno")[10] == 30


class TestAgeGroup:
    @patch(CALL)
    def test_answered(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ("13-15",)
        assert client.get_age_group(1002) == "13-15"
        assert mock_call.call_args.args[2].unpack() == (1002,)

    @patch(CALL)
    def test_refused(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = None
        assert client.get_age_group(1002) is None


class TestIsAvailable:
    @patch(CALL)
    def test_available(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ("1.0",)
        assert client.is_available() is True

    @patch(CALL)
    def test_not_available(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = None
        assert client.is_available() is False
